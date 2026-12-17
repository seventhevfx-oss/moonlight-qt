"""WRC SHIRONO broker web app."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import __version__
from .config import Settings
from .db import Database
from .secrets_box import SecretBox
from .service import BrokerService, ChooseDevice, PairingError
from .sunshine import SunshineClient, SunshineError, make_ssl_context, normalize_address

HERE = Path(__file__).parent
log = logging.getLogger("shirono")


class LoginRequired(Exception):
    pass


def create_app(
    settings: Settings | None = None,
    client_factory: Callable[[dict], SunshineClient] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.validate()

    db = Database(settings.database_path)
    box = SecretBox(settings.secret_key)

    def default_factory(ws: dict) -> SunshineClient:
        return SunshineClient(
            ws["api_url"],
            ws["api_username"],
            box.decrypt(ws["api_password_enc"]),
            cert_pem=ws["cert_pem"],
            allow_insecure=settings.allow_insecure_tls,
            timeout=max(10.0, settings.pairing_timeout + 5),
        )

    service = BrokerService(
        db,
        box,
        client_factory or default_factory,
        settings.pairing_timeout,
        daily_checkin=settings.daily_checkin,
        shift_hours=settings.shift_hours,
    )

    async def access_sync_loop() -> None:
        """Every minute: turn off devices whose shift has ended, retry hosts that were offline."""
        while True:
            try:
                failed = await asyncio.to_thread(service.sync_access)
                retry_left = await asyncio.to_thread(service.retry_pending_revocations, "shirono")
                if failed or retry_left:
                    log.warning("Access sync: %d device(s) not updated, %d unpair(s) pending", failed, retry_left)
            except Exception:  # noqa: BLE001 - keep the loop alive whatever happens
                log.exception("Access sync failed")
            await asyncio.sleep(settings.sync_interval)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task = asyncio.create_task(access_sync_loop()) if settings.sync_interval > 0 else None
        try:
            yield
        finally:
            if task:
                task.cancel()

    app = FastAPI(title="WRC SHIRONO broker", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie="shirono_session",
        same_site="lax",
        https_only=settings.secure_cookies,
        max_age=settings.session_hours * 3600,
    )
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["ts"] = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "never"
    templates.env.filters["hhmm"] = lambda t: time.strftime("%H:%M", time.localtime(t)) if t else ""

    app.state.settings = settings
    app.state.db = db
    app.state.service = service

    oauth = None
    if settings.oidc_enabled:
        from authlib.integrations.starlette_client import OAuth

        oauth = OAuth()
        oauth.register(
            name="sso",
            server_metadata_url=settings.oidc_metadata_url,
            client_id=settings.oidc_client_id,
            client_secret=settings.oidc_client_secret,
            client_kwargs={"scope": "openid email profile"},
        )

    # ---- helpers ----------------------------------------------------------------

    def client_ip(request: Request) -> str:
        if settings.trust_proxy_headers:
            forwarded = request.headers.get("x-forwarded-for", "")
            if forwarded:
                return normalize_address(forwarded.split(",")[0])
        return normalize_address(request.client.host if request.client else "")

    def csrf_token(request: Request) -> str:
        token = request.session.get("csrf")
        if not token:
            token = secrets.token_urlsafe(32)
            request.session["csrf"] = token
        return token

    def render(request: Request, template: str, status_code: int = 200, **ctx) -> HTMLResponse:
        ctx.update(
            request=request,
            user=getattr(request.state, "user", None),
            csrf=csrf_token(request),
            flash=request.session.pop("flash", None),
            settings=settings,
        )
        return templates.TemplateResponse(request, template, ctx, status_code=status_code)

    def flash(request: Request, message: str, kind: str = "ok") -> None:
        request.session["flash"] = {"message": message, "kind": kind}

    def redirect(url: str) -> RedirectResponse:
        return RedirectResponse(url, status_code=303)

    def current_user(request: Request):
        email = request.session.get("email")
        login_at = request.session.get("login_at", 0)
        if not email or time.time() - login_at > settings.session_hours * 3600:
            request.session.pop("email", None)
            raise LoginRequired()
        user = db.one("SELECT * FROM users WHERE email = ?", (email,))
        if user is None or user["disabled"]:
            request.session.clear()
            raise LoginRequired()
        request.state.user = user
        return user

    def admin_user(user=Depends(current_user)):
        if not user["is_admin"]:
            raise HTTPException(status_code=403, detail="Administrators only.")
        return user

    async def check_csrf(request: Request) -> None:
        form = await request.form()
        sent = form.get("csrf", "")
        if not sent or not secrets.compare_digest(str(sent), request.session.get("csrf", "")):
            raise HTTPException(status_code=400, detail="This form has expired. Go back, reload the page and try again.")

    def complete_login(request: Request, email: str, name: str, groups: list[str]) -> Response:
        email = email.strip().lower()
        domain = email.rsplit("@", 1)[-1]
        if settings.allowed_domains and domain not in settings.allowed_domains:
            db.audit(email, "login_denied", "", "domain not allowed", client_ip(request))
            return render(request, "login.html", status_code=403, error="This account is not allowed to sign in.")
        existing = db.one("SELECT disabled FROM users WHERE email = ?", (email,))
        if existing is not None and existing["disabled"]:
            db.audit(email, "login_denied", "", "user disabled", client_ip(request))
            return render(request, "login.html", status_code=403, error="Your access has been turned off. Contact IT.")
        is_admin = email in settings.admin_emails or (bool(settings.admin_group) and settings.admin_group in groups)
        db.upsert_user_on_login(email, name, is_admin)
        after = request.session.get("after_login", "/")
        request.session.clear()
        request.session.update(email=email, login_at=time.time(), csrf=secrets.token_urlsafe(32))
        db.audit(email, "login", "", "admin" if is_admin else "", client_ip(request))
        return redirect(after if after.startswith("/") and not after.startswith("//") else "/")

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired):
        return redirect("/login?next=" + quote(request.url.path))

    # ---- sign-in ------------------------------------------------------------------

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, reauth: int = 0):
        if reauth:
            request.session["after_login"] = "/?checkin=1"
        return render(request, "login.html",
                      notice="Sign in again to start your shift." if reauth else None)

    @app.get("/login/sso")
    async def login_sso(request: Request, fresh: int = 0):
        if oauth is None:
            raise HTTPException(404)
        extra = {}
        if fresh:
            # Ask the identity provider to sign the user in again rather than reuse its session.
            extra["prompt"] = "login"
            request.session["after_login"] = "/?checkin=1"
        return await oauth.sso.authorize_redirect(request, str(request.url_for("auth_callback")), **extra)

    @app.get("/auth/callback", name="auth_callback")
    async def auth_callback(request: Request):
        if oauth is None:
            raise HTTPException(404)
        try:
            token = await oauth.sso.authorize_access_token(request)
        except Exception:  # noqa: BLE001 - any IdP error means the sign-in failed
            return render(request, "login.html", status_code=400, error="Sign-in failed. Please try again.")
        info = token.get("userinfo") or {}
        email = info.get("email") or info.get("preferred_username") or ""
        if not email:
            return render(request, "login.html", status_code=400, error="Your account has no e-mail address.")
        groups = info.get(settings.oidc_groups_claim) or []
        if isinstance(groups, str):
            groups = [groups]
        return complete_login(request, email, info.get("name", ""), list(groups))

    @app.post("/login/dev")
    async def login_dev(request: Request, email: str = Form(...), _=Depends(check_csrf)):
        if not settings.dev_login:
            raise HTTPException(404)
        return complete_login(request, email, email.split("@")[0], [])

    @app.post("/logout")
    async def logout(request: Request, _=Depends(check_csrf)):
        if request.session.get("email"):
            db.audit(request.session["email"], "logout", "", "", client_ip(request))
        request.session.clear()
        return redirect("/login")

    # ---- artist pages ---------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, user=Depends(current_user)):
        workstations = db.query(
            """SELECT w.* FROM workstations w JOIN assignments a ON a.workstation_id = w.id
               WHERE a.email = ? ORDER BY w.name""",
            (user["email"],),
        )
        devices = db.query(
            """SELECT p.*, w.name AS ws_name FROM pairings p JOIN workstations w ON w.id = p.workstation_id
               WHERE p.email = ? ORDER BY w.name, p.created_at""",
            (user["email"],),
        )
        return render(request, "home.html", workstations=workstations, devices=devices,
                      shift_until=service.shift_end(user["email"]), now=time.time())

    @app.post("/shift/start")
    def start_shift(request: Request, user=Depends(current_user), _=Depends(check_csrf)):
        if not settings.daily_checkin:
            raise HTTPException(404)
        if time.time() - request.session.get("login_at", 0) > settings.checkin_reauth_minutes * 60:
            # A shift needs a recent sign-in with MFA, not a browser session from hours ago.
            email = user["email"]
            request.session.clear()
            db.audit(email, "reauth_required", "", "start shift", client_ip(request))
            if oauth is not None:
                return redirect("/login/sso?fresh=1")
            return redirect("/login?reauth=1")
        until, failed = service.start_shift(user["email"], user["email"], client_ip(request))
        end = time.strftime("%H:%M", time.localtime(until))
        if failed:
            flash(request, f"Shift started until {end}, but {failed} device(s) could not be turned on yet "
                           "because their workstation is offline. The broker keeps retrying.", "warn")
        else:
            flash(request, f"You can connect until {end}.")
        return redirect("/")

    @app.post("/shift/end")
    def end_shift(request: Request, user=Depends(current_user), _=Depends(check_csrf)):
        if not settings.daily_checkin:
            raise HTTPException(404)
        service.end_shift(user["email"], user["email"], client_ip(request))
        flash(request, "Shift ended. Your devices can no longer connect until you start a new shift.")
        return redirect("/")

    @app.get("/pair/{ws_id}", response_class=HTMLResponse)
    def pair_page(request: Request, ws_id: int, user=Depends(current_user)):
        ws = service.workstation(ws_id)
        if ws is None or not service.is_assigned(user["email"], ws_id):
            raise HTTPException(404)
        return render(request, "pair.html", ws=ws, choices=None)

    @app.post("/pair/{ws_id}", response_class=HTMLResponse)
    def pair_submit(
        request: Request,
        ws_id: int,
        pin: str = Form(...),
        device_label: str = Form(""),
        pairing_id: str = Form(""),
        user=Depends(current_user),
        _=Depends(check_csrf),
    ):
        ws = service.workstation(ws_id)
        if ws is None or not service.is_assigned(user["email"], ws_id):
            raise HTTPException(404)
        try:
            fresh = time.time() - request.session.get("login_at", 0) <= settings.checkin_reauth_minutes * 60
            result = service.pair(user["email"], ws_id, pin, device_label, client_ip(request), pairing_id or None,
                                  fresh_signin=fresh)
        except PairingError as exc:
            return render(request, "pair.html", status_code=400, ws=ws, choices=None, error=str(exc),
                          device_label=device_label)
        if isinstance(result, ChooseDevice):
            return render(request, "pair.html", ws=ws, choices=result.pending, pin=pin, device_label=device_label)
        if ws["screen2_address"]:
            flash(request, f"This device is now paired with {ws['name']}. Its second screen pairs by itself "
                           "in the next few seconds; no second PIN is needed.")
        else:
            flash(request, f"This device is now paired with {ws['name']}.")
        return redirect("/")

    @app.post("/devices/{pairing_id}/remove")
    def remove_own_device(request: Request, pairing_id: int, user=Depends(current_user), _=Depends(check_csrf)):
        row = db.one("SELECT * FROM pairings WHERE id = ? AND email = ?", (pairing_id, user["email"]))
        if row is None:
            raise HTTPException(404)
        if service.revoke_pairing(pairing_id, user["email"], "removed by owner", client_ip(request)):
            flash(request, "Device removed.")
        else:
            flash(request, "The workstation could not be reached. IT will finish removing the device.", "warn")
        return redirect("/")

    # ---- admin pages --------------------------------------------------------------------

    @app.get("/admin", response_class=HTMLResponse)
    def admin_home(request: Request, user=Depends(admin_user)):
        return render(
            request,
            "admin.html",
            workstations=db.query("SELECT * FROM workstations ORDER BY name"),
            assignments=db.query(
                """SELECT a.*, w.name AS ws_name FROM assignments a JOIN workstations w ON w.id = a.workstation_id
                   ORDER BY a.email, w.name"""
            ),
            users=db.query("SELECT * FROM users ORDER BY email"),
            pairings=db.query(
                """SELECT p.*, w.name AS ws_name FROM pairings p JOIN workstations w ON w.id = p.workstation_id
                   ORDER BY p.revoke_pending DESC, p.email"""
            ),
            shifts={u["email"]: service.shift_end(u["email"]) for u in db.query("SELECT email FROM users")},
            now=time.time(),
        )

    @app.post("/admin/workstations")
    def add_workstation(
        request: Request,
        name: str = Form(...),
        api_url: str = Form(...),
        stream_address: str = Form(...),
        api_username: str = Form(...),
        api_password: str = Form(...),
        cert_pem: str = Form(""),
        notes: str = Form(""),
        screen2_address: str = Form(""),
        user=Depends(admin_user),
        _=Depends(check_csrf),
    ):
        api_url = api_url.strip().rstrip("/")
        if not api_url.startswith("https://"):
            flash(request, "The Sunshine address must start with https://", "error")
            return redirect("/admin")
        try:
            make_ssl_context(cert_pem, settings.allow_insecure_tls)
        except Exception as exc:  # noqa: BLE001 - bad PEM text or missing certificate
            flash(request, f"Certificate problem: {exc}", "error")
            return redirect("/admin")
        try:
            db.execute(
                """INSERT INTO workstations (name, api_url, stream_address, api_username, api_password_enc,
                   cert_pem, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (name.strip(), api_url, stream_address.strip(), api_username.strip(), box.encrypt(api_password),
                 cert_pem.strip(), notes.strip(), time.time()),
            )
        except Exception:  # noqa: BLE001 - duplicate name
            flash(request, "A workstation with that name already exists.", "error")
            return redirect("/admin")
        db.audit(user["email"], "workstation_added", name.strip(), api_url, client_ip(request))
        if screen2_address.strip():
            row = db.one("SELECT id FROM workstations WHERE name = ?", (name.strip(),))
            try:
                service.set_screen2(row["id"], screen2_address, user["email"], client_ip(request))
            except (ValueError, SunshineError) as exc:
                flash(request, f"Added {name.strip()}, but screen 2 was not set: {exc}", "error")
                return redirect("/admin")
        flash(request, f"Added {name.strip()}. Use Check to confirm the broker can reach it.")
        return redirect("/admin")

    @app.post("/admin/workstations/{ws_id}/screen2")
    def set_screen2(request: Request, ws_id: int, screen2_address: str = Form(""), user=Depends(admin_user),
                    _=Depends(check_csrf)):
        try:
            linked = service.set_screen2(ws_id, screen2_address, user["email"], client_ip(request))
        except ValueError as exc:
            flash(request, str(exc), "error")
        except SunshineError as exc:
            flash(request, f"Saved, but screen 2 could not be reached yet: {exc}", "warn")
        else:
            if screen2_address.strip():
                flash(request, f"Screen 2 saved ({linked} device(s) linked). Each artist pairs the -screen2 computer once with a PIN on the sign-in page.")
            else:
                flash(request, "Screen 2 removed: this workstation is single monitor again.")
        return redirect(f"/admin/workstations/{ws_id}")

    @app.post("/admin/workstations/{ws_id}/delete")
    def delete_workstation(request: Request, ws_id: int, user=Depends(admin_user), _=Depends(check_csrf)):
        failed = service.delete_workstation(ws_id, user["email"], client_ip(request))
        if failed:
            flash(request, f"{failed} device(s) could not be unpaired, so the workstation was kept. "
                           "Bring it online and try again.", "error")
        else:
            flash(request, "Workstation removed and its devices unpaired.")
        return redirect("/admin")

    @app.get("/admin/workstations/{ws_id}", response_class=HTMLResponse)
    def workstation_detail(request: Request, ws_id: int, user=Depends(admin_user)):
        ws = service.workstation(ws_id)
        if ws is None:
            raise HTTPException(404)
        report, error = None, None
        try:
            report = service.reconcile(ws_id)
        except SunshineError as exc:
            error = str(exc)
        return render(request, "workstation.html", ws=ws, report=report, error=error)

    @app.post("/admin/workstations/{ws_id}/unmanaged/{client_uuid}/unpair")
    def unpair_unmanaged(request: Request, ws_id: int, client_uuid: str, user=Depends(admin_user),
                         _=Depends(check_csrf)):
        try:
            service.unpair_unmanaged(ws_id, client_uuid, user["email"], client_ip(request))
            flash(request, "Unmanaged device unpaired.")
        except (SunshineError, ValueError) as exc:
            flash(request, str(exc), "error")
        return redirect(f"/admin/workstations/{ws_id}")

    @app.post("/admin/pairings/{pairing_id}/forget")
    def forget_pairing(request: Request, pairing_id: int, ws_id: int = Form(...), user=Depends(admin_user),
                       _=Depends(check_csrf)):
        service.forget_missing(pairing_id, user["email"], client_ip(request))
        flash(request, "Record removed.")
        return redirect(f"/admin/workstations/{ws_id}")

    @app.post("/admin/assignments")
    def assign(request: Request, email: str = Form(...), workstation_id: int = Form(...), user=Depends(admin_user),
               _=Depends(check_csrf)):
        if "@" not in email:
            flash(request, "Enter the artist's e-mail address.", "error")
            return redirect("/admin")
        try:
            service.assign(email, workstation_id, user["email"], client_ip(request))
        except ValueError as exc:
            flash(request, str(exc), "error")
            return redirect("/admin")
        flash(request, f"Assigned to {email.strip().lower()}.")
        return redirect("/admin")

    @app.post("/admin/assignments/remove")
    def unassign(request: Request, email: str = Form(...), workstation_id: int = Form(...),
                 user=Depends(admin_user), _=Depends(check_csrf)):
        failed = service.unassign(email, workstation_id, user["email"], client_ip(request))
        if failed:
            flash(request, f"Assignment removed. {failed} device(s) could not be unpaired yet; "
                           "they are listed as pending.", "warn")
        else:
            flash(request, "Assignment removed and the artist's devices unpaired.")
        return redirect("/admin")

    @app.post("/admin/users/{email}/disable")
    def disable_user(request: Request, email: str, user=Depends(admin_user), _=Depends(check_csrf)):
        if email == user["email"]:
            flash(request, "You cannot turn off your own account.", "error")
            return redirect("/admin")
        failed = service.set_user_disabled(email, True, user["email"], client_ip(request))
        flash(request, f"{email} turned off." + (f" {failed} device(s) pending unpair." if failed else ""),
              "warn" if failed else "ok")
        return redirect("/admin")

    @app.post("/admin/users/{email}/enable")
    def enable_user(request: Request, email: str, user=Depends(admin_user), _=Depends(check_csrf)):
        service.set_user_disabled(email, False, user["email"], client_ip(request))
        flash(request, f"{email} turned back on.")
        return redirect("/admin")

    @app.post("/admin/users/{email}/end-shift")
    def admin_end_shift(request: Request, email: str, user=Depends(admin_user), _=Depends(check_csrf)):
        failed = service.end_shift(email, user["email"], client_ip(request))
        flash(request, f"Ended {email}'s shift." + (f" {failed} device(s) will be turned off when their "
                       "workstation is back online." if failed else ""), "warn" if failed else "ok")
        return redirect("/admin")

    @app.post("/admin/pairings/{pairing_id}/revoke")
    def revoke(request: Request, pairing_id: int, user=Depends(admin_user), _=Depends(check_csrf)):
        ok = service.revoke_pairing(pairing_id, user["email"], "revoked by admin", client_ip(request))
        flash(request, "Device unpaired." if ok else "Workstation unreachable; marked as pending.",
              "ok" if ok else "warn")
        return redirect("/admin")

    @app.post("/admin/revocations/retry")
    def retry(request: Request, user=Depends(admin_user), _=Depends(check_csrf)):
        left = service.retry_pending_revocations(user["email"], client_ip(request))
        flash(request, "All pending devices unpaired." if not left else f"{left} still pending.",
              "ok" if not left else "warn")
        return redirect("/admin")

    @app.get("/admin/audit", response_class=HTMLResponse)
    def audit_log(request: Request, user=Depends(admin_user)):
        rows = db.query("SELECT * FROM audit ORDER BY ts DESC LIMIT 500")
        return render(request, "audit.html", rows=rows)

    @app.get("/healthz")
    def health():
        db.one("SELECT 1")
        return JSONResponse({"status": "ok", "version": __version__})

    return app
