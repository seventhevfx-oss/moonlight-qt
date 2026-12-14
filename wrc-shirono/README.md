# WRC SHIRONO – build 0.3

WRC SHIRONO is built on open-source **Sunshine** (runs on each studio workstation) and **Moonlight** (the app artists connect from). This branch (`wrc-shirono`) of WRC's Moonlight fork adds:

| Folder | What it is | Status |
| --- | --- | --- |
| `wrc-shirono/broker/` | Sign-in and access service: single sign-on, workstation assignment, managed device pairing, daily check-in (shifts), instant revocation, audit log | Working, 29 automated tests passing |
| The two WRC SHIRONO commits on this branch | Changes to Moonlight: (1) blocks screenshots, screen recording and screen sharing of the stream window; (2) WRC SHIRONO branding | Full Linux build done and launched; Windows and macOS build on GitHub (section 4) |
| `wrc-shirono/branding/` | WRC SHIRONO logo as a vector (SVG) and a 1024 px icon, rebuilt from the WRC Studios logo | — |

Sunshine itself is **not modified**. The broker drives it through its existing web API.

---

## 1. How it fits together

```
 Artist's computer                       Studio network
 ┌──────────────────────┐   sign in   ┌──────────────────┐  admin API (HTTPS,   ┌─────────────────────┐
 │ Browser ─────────────┼────────────►│ SHIRONO broker   │  pinned certificate) │ Workstation         │
 │                      │             │ SSO, assignments,├─────────────────────►│ Sunshine host       │
 │ SHIRONO client       │   video,    │ pairing, audit   │                      │ (unmodified)        │
 │ (patched Moonlight) ◄┼─────────────┼──────────────────┼──────────────────────┤ NVENC / AMF encode  │
 └──────────────────────┘ pen, input  └──────────────────┘                      └─────────────────────┘
```

1. IT adds each workstation to the broker and assigns it to artists.
2. An artist signs in to the broker with their WRC account and sees their workstations.
3. In the client they add the workstation's address and click it. The client shows a 4-digit PIN.
4. They type that PIN into the broker. The broker approves the pairing on that workstation only if it is assigned to them.
5. When IT removes an assignment or turns off an account, the broker unpairs that artist's devices immediately. If a workstation is offline, the removal is queued and retried.

6. **Daily check-in:** a paired device can only connect during a shift. Each working day the artist signs in to the broker (SSO + MFA) and presses **Start shift**. The broker switches their devices on in Sunshine, and switches them off again when the shift ends (10 hours by default), which also ends any live stream.

Artists never see the Sunshine admin password, and devices paired any other way show up as "not paired through SHIRONO" so IT can remove them.

### Working from home over the studio VPN

| Step | Before | With WRC SHIRONO |
| --- | --- | --- |
| 1 | VPN, credentials + 2FA | Same VPN, credentials + 2FA |
| 2 | NoMachine, domain credentials | Broker: SSO + MFA, then **Start shift** |
| 3 | NoMachine session | SHIRONO client: click the workstation |
| 4 | Workstation login | Same Windows domain login, inside the stream |

Firewall rules for the VPN range → workstations:
- Allow TCP 47984, 47989, 48010 and UDP 47998, 47999, 48000 (Moonlight streaming).
- **Block TCP 47990** (Sunshine admin). Only the broker's server may reach it.
- A UDP-based VPN (WireGuard, IPsec, OpenVPN-UDP) works best. A TCP-based SSL VPN adds lag. If video stutters over the VPN, lower the packet size in the client's settings.

Replacing NoMachine features:
- **Blank the studio monitors:** set Sunshine's `dd_configuration_option = ensure_only_display` and stream a virtual display or a headless HDMI plug (Windows only), or keep remote seats in a locked room.
- **Lock when the artist leaves:** a short inactivity lock by Group Policy, plus in Sunshine's Desktop app an undo command `rundll32.exe user32.dll,LockWorkStation`.

---

## 2. Set up each workstation (Sunshine)

1. Install the current Sunshine release on the workstation (Windows or Linux).
2. Open the Sunshine web UI (`https://localhost:47990`) and create the admin username and password. Use a different password per workstation.
3. In **Configuration**, leave **Origin Web UI Allowed** at `lan` (`origin_web_ui_allowed = lan`). The broker must be on the studio LAN. Never expose port 47990 to the internet.
4. Copy the workstation's certificate for the broker. It is `credentials/cacert.pem` in Sunshine's config folder:
   - Windows: `C:\Program Files\Sunshine\config\credentials\cacert.pem`
   - Linux: `~/.config/sunshine/credentials/cacert.pem`
5. For colour work, turn on YUV 4:4:4 in the client (NVIDIA or Intel hosts; AMD cannot encode 4:4:4 today).

---

## 3. Run the broker

The broker is a Python program (Python 3.10 or newer); the same download runs on Linux and Windows. Run it on one server on the studio network that can reach every workstation's Sunshine port 47990.

**Linux**
```bash
sudo apt install python3 python3-venv      # if Python is not installed
cd broker
./run-broker.sh        # first run: sets everything up and creates .env with a new secret key
nano .env              # fill in the sign-in (SSO) settings
./run-broker.sh        # starts the broker on port 8080
```
To start it with the server, run it as a systemd service, or use Docker:
`docker build -t shirono-broker . && docker run --env-file .env -p 8080:8080 -v shirono:/var/lib/shirono -e SHIRONO_DATABASE=/var/lib/shirono/shirono.db shirono-broker`

**Windows**
1. Install Python from https://www.python.org/downloads/ and tick **Add python.exe to PATH**.
2. In the `broker` folder, double-click **run-broker.bat**. The first run sets everything up and creates `.env` with a new secret key.
3. Open `.env` in Notepad and fill in the sign-in (SSO) settings.
4. Double-click **run-broker.bat** again. The broker starts on port 8080.
To start it with the server, create a Windows Task Scheduler task "At startup" that runs `run-broker.bat`, or use a service wrapper such as NSSM.

**Put HTTPS in front of it** (IIS, nginx, Caddy or a load balancer) and set `SHIRONO_TRUST_PROXY_HEADERS=1`.

**Single sign-on (Microsoft Entra ID example):**
1. Entra admin centre → App registrations → New registration, name "WRC SHIRONO".
2. Redirect URI (Web): `https://shirono.wrcstudios.com/auth/callback`
3. Certificates & secrets → New client secret → copy it to `SHIRONO_OIDC_CLIENT_SECRET`.
4. Token configuration → Add groups claim (Security groups), if you want admins by group.
5. Set `SHIRONO_OIDC_METADATA_URL` to `https://login.microsoftonline.com/<tenant-id>/v2.0/.well-known/openid-configuration`.

Okta, Google Workspace and Keycloak work the same way through their OpenID Connect metadata URL.

**Daily check-in settings** (in `.env`):
- `SHIRONO_DAILY_CHECKIN=1` – on by default. Set to 0 to let paired devices connect at any time.
- `SHIRONO_SHIFT_HOURS=10` – how long a shift lasts.
- `SHIRONO_CHECKIN_REAUTH_MINUTES=15` – starting or extending a shift needs a sign-in this recent; otherwise the broker sends the artist back to SSO with `prompt=login`. Whether the identity provider asks for MFA again depends on its own policy: in Entra ID, set a Conditional Access sign-in frequency for the SHIRONO app.
- `SHIRONO_SYNC_INTERVAL=60` – how often (seconds) the broker switches off expired devices and retries offline workstations.
- Set `TZ` (for example `TZ=Asia/Kolkata`) so shift times show in studio time.

Run the broker as **one process** (one uvicorn worker), because the shift timer runs inside it.

**Try it locally without SSO:** set `SHIRONO_DEV_LOGIN=1 SHIRONO_SECURE_COOKIES=0` and sign in by typing an e-mail. Never use this mode in production; the broker refuses to start with both SSO and dev sign-in turned on.

**Run the tests:** `pip install pytest && python -m pytest`

---

## 4. The WRC SHIRONO client (patched Moonlight)

### What the two patches change
**Patch 1 – screenshot protection**
- Windows 10 2004 and later: the stream window is invisible to screenshots, the Snipping Tool, OBS, and Teams/Zoom screen sharing (`WDA_EXCLUDEFROMCAPTURE`). Older Windows shows a black rectangle instead.
- macOS: the window is marked as not shareable (`NSWindowSharingNone`). Some newer capture tools on recent macOS versions may ignore this; test on your macOS versions.
- Linux: no operating-system mechanism exists, so the setting is greyed out.
- New setting **Block screenshots and screen recording of the stream**, on by default.

**Patch 2 – branding and studio defaults**
- Name WRC SHIRONO everywhere artists see it: window titles, messages, Start menu, installer, macOS app name.
- WRC logo as the app and installer icon; WRC colours (Night background, Deep Steel toolbar, Steel accent).
- Own installer identity and settings store, so it installs alongside a stock Moonlight without touching it.
- No update checks against the public Moonlight project, no Discord button, Discord status sharing off by default.
- The program file is still named `Moonlight.exe` / `Moonlight.app` so Moonlight's build scripts keep working; artists see "WRC SHIRONO".

**Locking screenshot protection on (IT policy).** Set `enforcecaptureprotection=true` in the client's settings store, or set the environment variable `SHIRONO_ENFORCE_CAPTURE_PROTECTION=1`:
- Windows registry: `HKCU\Software\WRC Studios\WRC SHIRONO`, value `enforcecaptureprotection` (REG_SZ `true`) – push it with Group Policy Preferences.
- macOS: `defaults write com.wrcstudios.WRC\ SHIRONO enforcecaptureprotection -bool true` – or a configuration profile.
- Linux: `~/.config/WRC Studios/WRC SHIRONO.conf`, line `enforcecaptureprotection=true` under `[General]`.

Nothing stops a phone camera. Treat this as a deterrent, not a guarantee.

### Windows, macOS and Linux builds (GitHub Actions)
Every push to this branch runs Moonlight's **Build** workflow on GitHub's servers. Open the repository's **Actions** tab, pick the latest run of **Build** on `wrc-shirono`, and download from **Artifacts**:
- `WRC-SHIRONO-Windows-Installer-…` – the Windows installer (`MoonlightSetup-….exe`; it installs as WRC SHIRONO)
- `Moonlight-Windows-x64-…` and `Moonlight-Windows-arm64-…` – portable copies of the Windows program files
- `Moonlight-macOS-…` – the macOS .dmg
- the Linux AppImage

The **WRC SHIRONO broker tests** workflow runs the sign-in service's tests on every change to `wrc-shirono/broker`.

To update Moonlight later: fetch the new upstream release, rebase this branch onto it, fix any conflicts in the two WRC SHIRONO commits, and push.

### Code signing (automatic once the secrets are set)
The build signs everything by itself as soon as the right secrets exist in the repository (**Settings → Secrets and variables → Actions → New repository secret**). Without them it builds unsigned, as before. A **Check signatures** step in the build log confirms what was signed.

**Windows – DigiCert KeyLocker (cloud signing, recommended for GitHub builds)**

| Secret | What to put in it |
| --- | --- |
| `SM_HOST` | Your KeyLocker host URL from DigiCert ONE |
| `SM_API_KEY` | KeyLocker API key |
| `SM_CLIENT_CERT_FILE_B64` | The client authentication certificate (.p12), base64-encoded |
| `SM_CLIENT_CERT_PASSWORD` | That .p12 file's password |
| `SM_CODE_SIGNING_CERT_SHA1_HASH` | The SHA-1 fingerprint of your code-signing certificate |

**Windows – certificate file (.pfx), e.g. from WRC's internal certificate authority**

| Secret | What to put in it |
| --- | --- |
| `WINDOWS_PFX_BASE64` | The .pfx file, base64-encoded |
| `WINDOWS_PFX_PASSWORD` | The .pfx password |

Public certificate authorities no longer hand out .pfx files (their keys must stay on secure hardware), so this option is for an internal company certificate. Windows PCs trust it only if IT deploys the internal root certificate to them by Group Policy. If both KeyLocker and .pfx secrets are set, KeyLocker is used.

Signed: `Moonlight.exe` and every DLL, both MSI packages, and the setup bundle. Timestamped by DigiCert's public timestamp server, so signatures stay valid after the certificate expires.

**macOS – Apple Developer ID**

| Secret | What to put in it |
| --- | --- |
| `MACOS_CERTIFICATE_P12_BASE64` | The "Developer ID Application" certificate exported from Keychain Access as .p12, base64-encoded |
| `MACOS_CERTIFICATE_PASSWORD` | That .p12 file's password |
| `MACOS_SIGNING_IDENTITY` | The certificate's full name, e.g. `Developer ID Application: WRC Studios Pvt Ltd (AB12CD34EF)` |
| `APPLE_ID` | The Apple ID e-mail of the developer account (for notarisation) |
| `APPLE_APP_PASSWORD` | An app-specific password for that Apple ID (appleid.apple.com → Sign-In and Security) |
| `APPLE_TEAM_ID` | The 10-character Team ID from the developer account |

With the first three, the app and DMG are signed. With all six, the DMG is also notarised by Apple and stapled, so it opens on any Mac without warnings.

**Base64-encoding a file:** Windows PowerShell: `[Convert]::ToBase64String([IO.File]::ReadAllBytes("cert.pfx")) | Set-Clipboard`. macOS/Linux: `base64 -i cert.p12 | pbcopy` (macOS) or `base64 -w0 cert.p12` (Linux).

Keep these secrets only in GitHub. Never commit certificate files or passwords to the repository.

### Linux
The AppImage from the build artifacts: make it executable (`chmod +x`) and run it. It was built on Ubuntu 24.04, so it needs a distribution from 2024 or newer. It was not tested against a real workstation or GPU here; a slower fallback for very old Intel/AMD video drivers is left out of this Linux build.

The app icon is a vector redraw of the WRC Studios logo (`branding/wrc-shirono-logo.svg`), so it stays sharp at every size.

### Licence
Moonlight is GPL-3.0. Using this client inside WRC is fine. If you give it to anyone outside WRC (freelancers, vendors), you must also offer them the source code – these patches plus Moonlight's source. Ask your lawyer before any outside distribution.

---

## 5. Licences – read before distributing

- **Moonlight is GPL-3.0.** The patched client may be used inside WRC. If you ever give it to anyone outside WRC (freelancers, vendors, clients), you must also offer them the full source code of your modified version. Get legal advice; this is not legal advice.
- **The broker is WRC's own code** and does not include any Sunshine or Moonlight code, so it is not bound by the GPL.
- **HEVC patents:** Sunshine's own legal notes say its licence does not grant rights to the video encoders. Check codec licensing with your lawyer for any distribution.

---

## 6. Still to build

| Feature | Plan | Size |
| --- | --- | --- |
| Visible watermark (user, time) on the stream | Add an overlay type to Moonlight's renderers (about 12 renderer files) | Medium |
| One-click pairing from the client | Client signs in to the broker and sends the PIN itself, so the artist never types it | Medium |
| Signed installers | Windows code-signing certificate; Apple Developer ID signing and notarisation | Small (needs certificates) |
| USB redirection | Bundle USB/IP (usbip-win2 on Windows, usbip on Linux), with an allow-list controlled by the broker | Large |
| Shared sessions / view-only viewers | Changes to Sunshine's stream fan-out and Moonlight's input handling | Large |
| AMD 4:4:4 | Not possible with AMD's current hardware encoders; use NVIDIA hosts for colour-critical seats | Hardware limit |
