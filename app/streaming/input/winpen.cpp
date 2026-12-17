#include "winpen.h"

#include <Limelight.h>

#ifdef _WIN32

#include "streaming/streamutils.h"

#include <SDL_syswm.h>
#include <windows.h>

#include <math.h>

namespace {

struct PenState {
    bool active = false;
    bool captureActive = false;
    HWND hwnd = nullptr;
    SDL_Window* window = nullptr;
    int streamWidth = 0;
    int streamHeight = 0;
    bool inContact = false;
    bool hovering = false;
};

PenState g_Pen;

const double k_Pi = 3.14159265358979323846;

// Windows reports tilt as two angles (X-Z and Y-Z planes, -90..90 degrees). The
// stream wants the angle from vertical (0..90) plus the direction it leans to
// (0..359), the inverse of how the workstation turns them back into X/Y tilt.
void tiltToStream(int tiltXDeg, int tiltYDeg, uint8_t& tilt, uint16_t& rotation)
{
    double tx = SDL_clamp(tiltXDeg, -89, 89) * k_Pi / 180.0;
    double ty = SDL_clamp(tiltYDeg, -89, 89) * k_Pi / 180.0;
    double a = tan(tx);
    double b = tan(ty);
    double r = sqrt(a * a + b * b);

    tilt = (uint8_t)SDL_clamp((int)lround(atan(r) * 180.0 / k_Pi), 0, 90);

    double azimuth = atan2(-a, b) * 180.0 / k_Pi;
    if (azimuth < 0) {
        azimuth += 360.0;
    }
    rotation = (uint16_t)((int)lround(azimuth) % 360);
}

void sendPenInfo(const POINTER_PEN_INFO& pen, bool leaving)
{
    const POINTER_INFO& pi = pen.pointerInfo;

    // Position: screen pixels -> window -> video area (the picture can be letterboxed)
    POINT pt = pi.ptPixelLocation;
    ScreenToClient(g_Pen.hwnd, &pt);

    RECT client;
    GetClientRect(g_Pen.hwnd, &client);
    int windowWidth = client.right - client.left;
    int windowHeight = client.bottom - client.top;
    if (windowWidth <= 0 || windowHeight <= 0) {
        return;
    }

    SDL_Rect src = { 0, 0, g_Pen.streamWidth, g_Pen.streamHeight };
    SDL_Rect dst = { 0, 0, windowWidth, windowHeight };
    StreamUtils::scaleSourceToDestinationSurface(&src, &dst);
    if (dst.w <= 0 || dst.h <= 0) {
        return;
    }

    bool outside = pt.x < dst.x || pt.y < dst.y || pt.x >= dst.x + dst.w || pt.y >= dst.y + dst.h;
    float x = SDL_clamp((float)(pt.x - dst.x) / dst.w, 0.0f, 1.0f);
    float y = SDL_clamp((float)(pt.y - dst.y) / dst.h, 0.0f, 1.0f);

    // Eraser end (inverted while hovering, eraser while touching)
    uint8_t tool = (pen.penFlags & (PEN_FLAG_INVERTED | PEN_FLAG_ERASER)) ? LI_TOOL_TYPE_ERASER : LI_TOOL_TYPE_PEN;

    // Side (barrel) button
    uint8_t buttons = (pen.penFlags & PEN_FLAG_BARREL) ? LI_PEN_BUTTON_PRIMARY : 0;

    // Pressure 0..1024 -> 0..1 (0 = unknown)
    float pressure = (pen.penMask & PEN_MASK_PRESSURE) ? SDL_clamp(pen.pressure / 1024.0f, 0.0f, 1.0f) : 0.0f;

    uint8_t tilt = LI_TILT_UNKNOWN;
    uint16_t rotation = LI_ROT_UNKNOWN;
    if ((pen.penMask & PEN_MASK_TILT_X) && (pen.penMask & PEN_MASK_TILT_Y)) {
        tiltToStream(pen.tiltX, pen.tiltY, tilt, rotation);
    }

    bool contact = (pi.pointerFlags & POINTER_FLAG_INCONTACT) != 0;
    bool inRange = (pi.pointerFlags & POINTER_FLAG_INRANGE) != 0;

    uint8_t eventType;
    if (pi.pointerFlags & (POINTER_FLAG_UP | POINTER_FLAG_CANCELED)) {
        eventType = LI_TOUCH_EVENT_UP;
        contact = false;
    }
    else if (contact) {
        eventType = g_Pen.inContact ? LI_TOUCH_EVENT_MOVE : LI_TOUCH_EVENT_DOWN;
        // A new stroke starting outside the picture is not sent
        if (!g_Pen.inContact && outside) {
            return;
        }
    }
    else if (inRange && !leaving && !outside) {
        eventType = LI_TOUCH_EVENT_HOVER;
        pressure = 0.0f; // distance unknown
    }
    else {
        if (!g_Pen.hovering) {
            return;
        }
        eventType = LI_TOUCH_EVENT_HOVER_LEAVE;
    }

    if (eventType == LI_TOUCH_EVENT_UP && !g_Pen.inContact) {
        return;
    }

    LiSendPenEvent(eventType, tool, buttons, x, y, pressure, 0.0f, 0.0f, rotation, tilt);

    g_Pen.inContact = contact;
    g_Pen.hovering = inRange && eventType != LI_TOUCH_EVENT_HOVER_LEAVE;
}

void SDLCALL windowsMessageHook(void* /*userdata*/, void* hWnd, unsigned int message, Uint64 wParam, Sint64 /*lParam*/)
{
    if (!g_Pen.active || !g_Pen.captureActive || (HWND)hWnd != g_Pen.hwnd) {
        return;
    }

    switch (message) {
    case WM_POINTERDOWN:
    case WM_POINTERUPDATE:
    case WM_POINTERUP:
    case WM_POINTERLEAVE:
    case WM_POINTERCAPTURECHANGED:
        break;
    default:
        return;
    }

    UINT32 pointerId = GET_POINTERID_WPARAM(wParam);
    POINTER_INPUT_TYPE type = PT_POINTER;
    if (!GetPointerType(pointerId, &type) || type != PT_PEN) {
        return;
    }

    if (message == WM_POINTERCAPTURECHANGED) {
        if (g_Pen.inContact || g_Pen.hovering) {
            LiSendPenEvent(LI_TOUCH_EVENT_CANCEL_ALL, LI_TOOL_TYPE_PEN, 0, 0, 0, 0, 0, 0, LI_ROT_UNKNOWN, LI_TILT_UNKNOWN);
            g_Pen.inContact = false;
            g_Pen.hovering = false;
        }
        return;
    }

    // Fast pens report several samples per message: send them all, oldest first,
    // so strokes stay smooth
    POINTER_PEN_INFO history[32];
    UINT32 count = SDL_arraysize(history);
    if (message == WM_POINTERUPDATE && GetPointerPenInfoHistory(pointerId, &count, history) && count > 1) {
        count = SDL_min(count, (UINT32)SDL_arraysize(history));
        for (int i = (int)count - 1; i >= 0; i--) {
            sendPenInfo(history[i], false);
        }
        return;
    }

    POINTER_PEN_INFO pen;
    if (GetPointerPenInfo(pointerId, &pen)) {
        sendPenInfo(pen, message == WM_POINTERLEAVE);
    }
}

// While WRC SHIRONO reads the pen itself, SDL must not also turn it into mouse
// or touch events (the workstation would get every movement twice)
void applySdlPenHints()
{
    const char* value = (g_Pen.active && g_Pen.captureActive) ? "0" : "1";
    SDL_SetHint("SDL_PEN_MOUSE_EVENTS", value);
    SDL_SetHint("SDL_PEN_TOUCH_EVENTS", value);
}

}

bool WinPen::start(SDL_Window* window, int streamWidth, int streamHeight, bool captureActive)
{
    stop();

    if (!(LiGetHostFeatureFlags() & LI_FF_PEN_TOUCH_EVENTS)) {
        SDL_LogInfo(SDL_LOG_CATEGORY_APPLICATION, "Pen: the workstation does not accept pen events; the pen works as a mouse");
        return false;
    }

    SDL_SysWMinfo info;
    SDL_VERSION(&info.version);
    if (!SDL_GetWindowWMInfo(window, &info) || info.subsystem != SDL_SYSWM_WINDOWS) {
        return false;
    }

    g_Pen = PenState();
    g_Pen.hwnd = info.info.win.window;
    g_Pen.window = window;
    g_Pen.streamWidth = streamWidth;
    g_Pen.streamHeight = streamHeight;
    g_Pen.active = true;
    g_Pen.captureActive = captureActive;

    SDL_SetWindowsMessageHook(windowsMessageHook, nullptr);
    applySdlPenHints();

    SDL_LogInfo(SDL_LOG_CATEGORY_APPLICATION, "Pen: reading pressure, tilt, eraser and side button from Windows Ink");
    return true;
}

void WinPen::stop()
{
    if (!g_Pen.active) {
        return;
    }

    SDL_SetWindowsMessageHook(nullptr, nullptr);
    if (g_Pen.inContact || g_Pen.hovering) {
        LiSendPenEvent(LI_TOUCH_EVENT_CANCEL_ALL, LI_TOOL_TYPE_PEN, 0, 0, 0, 0, 0, 0, LI_ROT_UNKNOWN, LI_TILT_UNKNOWN);
    }
    g_Pen = PenState();
    applySdlPenHints();
}

bool WinPen::isActive()
{
    return g_Pen.active;
}

void WinPen::setCaptureActive(bool active)
{
    if (!g_Pen.active) {
        return;
    }

    if (!active && (g_Pen.inContact || g_Pen.hovering)) {
        LiSendPenEvent(LI_TOUCH_EVENT_CANCEL_ALL, LI_TOOL_TYPE_PEN, 0, 0, 0, 0, 0, 0, LI_ROT_UNKNOWN, LI_TILT_UNKNOWN);
        g_Pen.inContact = false;
        g_Pen.hovering = false;
    }
    g_Pen.captureActive = active;

    // With the stream bar open or the pointer released, the pen acts as a normal
    // pen/mouse on the artist's PC again
    applySdlPenHints();
}

#else

bool WinPen::start(SDL_Window*, int, int, bool) { return false; }
void WinPen::stop() {}
bool WinPen::isActive() { return false; }
void WinPen::setCaptureActive(bool) {}

#endif
