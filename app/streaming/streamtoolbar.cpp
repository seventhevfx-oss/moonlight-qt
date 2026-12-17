#include "streamtoolbar.h"
#include "path.h"

#include <QCoreApplication>
#include <QString>
#include <QStringList>

#include <math.h>
#include <stdlib.h>

// WRC palette
static const Uint32 k_BarColor       = 0xEB1E2E36; // background, ~92% opaque
static const Uint32 k_BarBorderColor = 0xFF3E5F6E; // primary
static const Uint32 k_AccentColor    = 0xFF769AAC; // accent
static const Uint32 k_HoverColor     = 0x66769AAC; // accent, translucent
static const Uint32 k_PressColor     = 0x99769AAC;
static const Uint32 k_CloseHover     = 0xD9C0392B; // red for Disconnect
static const Uint32 k_TextColor      = 0xFFF2F5F7;
static const Uint32 k_SeparatorColor = 0x803E5F6E;

namespace {

inline float clampf(float v, float lo, float hi)
{
    return v < lo ? lo : (v > hi ? hi : v);
}

// Composite a straight-alpha ARGB colour over one pixel, with extra coverage (0..1)
inline void blendPixel(SDL_Surface* s, int x, int y, Uint32 color, float coverage)
{
    if (x < 0 || y < 0 || x >= s->w || y >= s->h || coverage <= 0.0f) {
        return;
    }

    Uint32* p = (Uint32*)((Uint8*)s->pixels + y * s->pitch) + x;

    float sa = ((color >> 24) & 0xFF) / 255.0f * clampf(coverage, 0.0f, 1.0f);
    if (sa <= 0.0f) {
        return;
    }

    float sr = (color >> 16) & 0xFF, sg = (color >> 8) & 0xFF, sb = color & 0xFF;
    Uint32 d = *p;
    float da = ((d >> 24) & 0xFF) / 255.0f;
    float dr = (d >> 16) & 0xFF, dg = (d >> 8) & 0xFF, db = d & 0xFF;

    float oa = sa + da * (1.0f - sa);
    float r = (sr * sa + dr * da * (1.0f - sa)) / oa;
    float g = (sg * sa + dg * da * (1.0f - sa)) / oa;
    float b = (sb * sa + db * da * (1.0f - sa)) / oa;

    *p = ((Uint32)(oa * 255.0f + 0.5f) << 24) |
         ((Uint32)clampf(r + 0.5f, 0, 255) << 16) |
         ((Uint32)clampf(g + 0.5f, 0, 255) << 8) |
         (Uint32)clampf(b + 0.5f, 0, 255);
}

// Antialiased filled rounded rectangle
void fillRoundRect(SDL_Surface* s, float x, float y, float w, float h, float radius, Uint32 color)
{
    int x0 = SDL_max(0, (int)floorf(x)), x1 = SDL_min(s->w, (int)ceilf(x + w));
    int y0 = SDL_max(0, (int)floorf(y)), y1 = SDL_min(s->h, (int)ceilf(y + h));
    float cx = x + w / 2, cy = y + h / 2;
    float hx = w / 2 - radius, hy = h / 2 - radius;

    for (int py = y0; py < y1; py++) {
        for (int px = x0; px < x1; px++) {
            float qx = fabsf(px + 0.5f - cx) - hx;
            float qy = fabsf(py + 0.5f - cy) - hy;
            float ox = SDL_max(qx, 0.0f), oy = SDL_max(qy, 0.0f);
            float dist = sqrtf(ox * ox + oy * oy) + SDL_min(SDL_max(qx, qy), 0.0f) - radius;
            blendPixel(s, px, py, color, 0.5f - dist);
        }
    }
}

// Antialiased thick line segment
void drawSegment(SDL_Surface* s, float ax, float ay, float bx, float by, float thickness, Uint32 color)
{
    float pad = thickness + 1;
    int x0 = SDL_max(0, (int)floorf(SDL_min(ax, bx) - pad)), x1 = SDL_min(s->w, (int)ceilf(SDL_max(ax, bx) + pad));
    int y0 = SDL_max(0, (int)floorf(SDL_min(ay, by) - pad)), y1 = SDL_min(s->h, (int)ceilf(SDL_max(ay, by) + pad));
    float vx = bx - ax, vy = by - ay;
    float len2 = vx * vx + vy * vy;

    for (int py = y0; py < y1; py++) {
        for (int px = x0; px < x1; px++) {
            float wx = px + 0.5f - ax, wy = py + 0.5f - ay;
            float t = len2 > 0 ? clampf((wx * vx + wy * vy) / len2, 0, 1) : 0;
            float dx = wx - t * vx, dy = wy - t * vy;
            float dist = sqrtf(dx * dx + dy * dy) - thickness / 2;
            blendPixel(s, px, py, color, 0.5f - dist);
        }
    }
}

void drawRectOutline(SDL_Surface* s, float x, float y, float w, float h, float thickness, Uint32 color)
{
    drawSegment(s, x, y, x + w, y, thickness, color);
    drawSegment(s, x + w, y, x + w, y + h, thickness, color);
    drawSegment(s, x + w, y + h, x, y + h, thickness, color);
    drawSegment(s, x, y + h, x, y, thickness, color);
}

// Composite a TTF-rendered ARGB8888 surface onto the toolbar surface
void blitText(SDL_Surface* dst, SDL_Surface* text, int x, int y)
{
    SDL_Surface* converted = SDL_ConvertSurfaceFormat(text, SDL_PIXELFORMAT_ARGB8888, 0);
    if (converted == nullptr) {
        return;
    }

    SDL_LockSurface(converted);
    for (int ty = 0; ty < converted->h; ty++) {
        Uint32* row = (Uint32*)((Uint8*)converted->pixels + ty * converted->pitch);
        for (int tx = 0; tx < converted->w; tx++) {
            Uint32 c = row[tx];
            if (c >> 24) {
                blendPixel(dst, x + tx, y + ty, c, 1.0f);
            }
        }
    }
    SDL_UnlockSurface(converted);
    SDL_FreeSurface(converted);
}

SDL_Color toSdlColor(Uint32 argb)
{
    SDL_Color c;
    c.a = (argb >> 24) & 0xFF;
    c.r = (argb >> 16) & 0xFF;
    c.g = (argb >> 8) & 0xFF;
    c.b = argb & 0xFF;
    return c;
}

}

StreamToolbar::StreamToolbar(Overlay::OverlayManager& overlayManager)
    : m_OverlayManager(overlayManager),
      m_Window(nullptr),
      m_Visible(false),
      m_HoverButton(ButtonNone),
      m_PressedButton(ButtonNone),
      m_FullScreen(true),
      m_HasAnchor(false),
      m_AnchorX(0),
      m_AnchorW(0),
      m_PixelWidth(0),
      m_PixelRatio(1.0f),
      m_UiScale(1.0f),
      m_Font(nullptr),
      m_FontPixelSize(0),
      m_BarRect{},
      m_TitleRect{},
      m_ButtonRects{}
{
}

StreamToolbar::~StreamToolbar()
{
    if (m_Font != nullptr) {
        TTF_CloseFont(m_Font);
    }
}

void StreamToolbar::setWindow(SDL_Window* window)
{
    m_Window = window;
}

void StreamToolbar::updateMetrics()
{
    int winW = 0, winH = 0, pixW = 0, pixH = 0;

    SDL_GetWindowSize(m_Window, &winW, &winH);
#if SDL_VERSION_ATLEAST(2, 26, 0)
    SDL_GetWindowSizeInPixels(m_Window, &pixW, &pixH);
#else
    pixW = winW;
    pixH = winH;
#endif

    if (winW <= 0 || pixW <= 0) {
        winW = pixW = 1280;
    }

    m_PixelWidth = pixW;
    m_PixelRatio = (float)pixW / (float)winW;

    float scale = m_PixelRatio;
#ifdef Q_OS_WIN32
    // Windows reports pixels directly, so follow the display scaling setting
    float ddpi = 0;
    int display = SDL_GetWindowDisplayIndex(m_Window);
    if (display >= 0 && SDL_GetDisplayDPI(display, &ddpi, nullptr, nullptr) == 0 && ddpi > 0) {
        scale *= ddpi / 96.0f;
    }
#endif
    m_UiScale = clampf(scale, 1.0f, 4.0f);
}

bool StreamToolbar::ensureFont()
{
    int wanted = (int)(15 * m_UiScale + 0.5f);
    if (m_Font != nullptr && m_FontPixelSize == wanted) {
        return true;
    }

    if (m_Font != nullptr) {
        TTF_CloseFont(m_Font);
        m_Font = nullptr;
    }

    // Use the system's interface font so the bar looks native
    QStringList candidates;
#if defined(Q_OS_WIN32)
    QString windir = qEnvironmentVariable("WINDIR", "C:\\Windows");
    candidates << windir + "\\Fonts\\segoeuisb.ttf" << windir + "\\Fonts\\segoeui.ttf" << windir + "\\Fonts\\arial.ttf";
#elif defined(Q_OS_DARWIN)
    candidates << "/System/Library/Fonts/SFNS.ttf" << "/System/Library/Fonts/Helvetica.ttc" << "/Library/Fonts/Arial.ttf";
#else
    candidates << "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
               << "/usr/share/fonts/dejavu/DejaVuSans.ttf"
               << "/usr/share/fonts/TTF/DejaVuSans.ttf"
               << "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf"
               << "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"
               << "/usr/share/fonts/noto/NotoSans-Regular.ttf"
               << "/usr/share/fonts/google-noto/NotoSans-Regular.ttf"
               << "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf";
#endif

    for (const QString& path : candidates) {
        m_Font = TTF_OpenFont(path.toUtf8().constData(), wanted);
        if (m_Font != nullptr) {
            break;
        }
    }

    if (m_Font == nullptr) {
        // Fall back to the font bundled with the app
        if (m_FallbackFontData.isEmpty()) {
            m_FallbackFontData = Path::readDataFile("ModeSeven.ttf");
        }
        if (!m_FallbackFontData.isEmpty()) {
            m_Font = TTF_OpenFontRW(SDL_RWFromConstMem(m_FallbackFontData.constData(), m_FallbackFontData.size()),
                                    1, wanted);
        }
    }

    if (m_Font == nullptr) {
        SDL_LogWarn(SDL_LOG_CATEGORY_APPLICATION,
                    "Stream toolbar: no font could be loaded: %s",
                    TTF_GetError());
        return false;
    }

    m_FontPixelSize = wanted;
    return true;
}

static const char* buttonLabel(int button, bool fullScreen)
{
    switch (button) {
    case StreamToolbar::ButtonMinimize:
        return "Minimize";
    case StreamToolbar::ButtonToggleWindow:
        return fullScreen ? "Window" : "Full screen";
    case StreamToolbar::ButtonDisconnect:
        return "Disconnect";
    default:
        return "";
    }
}

static const char* k_TitleText = "WRC SHIRONO";

void StreamToolbar::layout()
{
    float s = m_UiScale;
    bool fullScreen = m_FullScreen;

    int barH = (int)(46 * s);
    int padX = (int)(14 * s);
    int btnH = (int)(32 * s);
    int btnPad = (int)(12 * s);
    int iconW = (int)(14 * s);
    int iconGap = (int)(8 * s);
    int btnGap = (int)(4 * s);
    int sepGap = (int)(14 * s);

    int textW = 0, textH = 0;
    TTF_SizeUTF8(m_Font, k_TitleText, &textW, &textH);

    int x = padX;
    m_TitleRect = { x, (barH - textH) / 2, textW, textH };
    x += textW + sepGap * 2; // separator sits in the middle of this gap

    for (int i = 0; i < ButtonCount; i++) {
        TTF_SizeUTF8(m_Font, buttonLabel(i, fullScreen), &textW, &textH);
        int w = btnPad + iconW + iconGap + textW + btnPad;
        m_ButtonRects[i] = { x, (barH - btnH) / 2, w, btnH };
        x += w + btnGap;
    }

    int barW = x - btnGap + padX - (int)(6 * s);

    // Centred on the window, or on the anchor (main monitor) across all monitors
    int centreX = m_PixelWidth / 2;
    if (m_HasAnchor) {
        centreX = (int)((m_AnchorX + m_AnchorW / 2.0f) * m_PixelRatio);
    }
    int barX = SDL_max(0, SDL_min(centreX - barW / 2, m_PixelWidth - barW));
    m_BarRect = { barX, 0, barW, barH };
}

void StreamToolbar::render()
{
    if (m_Window == nullptr || !ensureFont()) {
        return;
    }

    layout();

    float s = m_UiScale;
    bool fullScreen = m_FullScreen;

    // Renderers place this overlay centred on the window. When the bar is not in
    // the centre (across all monitors), widen the image with transparent space on
    // one side so the bar itself lands in the right place.
    int barMid2 = 2 * m_BarRect.x + m_BarRect.w;   // twice the bar's centre
    int surfaceW = m_BarRect.w;
    int barOffset = 0;
    if (barMid2 < m_PixelWidth - 1) {
        surfaceW = m_PixelWidth - 2 * m_BarRect.x;
        barOffset = 0;
    }
    else if (barMid2 > m_PixelWidth + 1) {
        surfaceW = 2 * (m_BarRect.x + m_BarRect.w) - m_PixelWidth;
        barOffset = surfaceW - m_BarRect.w;
    }

    SDL_Surface* full = SDL_CreateRGBSurfaceWithFormat(0, surfaceW, m_BarRect.h, 32, SDL_PIXELFORMAT_ARGB8888);
    SDL_Surface* surface = SDL_CreateRGBSurfaceWithFormat(0, m_BarRect.w, m_BarRect.h, 32, SDL_PIXELFORMAT_ARGB8888);
    if (surface == nullptr || full == nullptr) {
        SDL_FreeSurface(surface);
        SDL_FreeSurface(full);
        return;
    }
    SDL_FillRect(full, nullptr, 0);
    SDL_FillRect(surface, nullptr, 0);
    SDL_LockSurface(surface);

    // Bar with square top corners (it hangs from the top edge) and rounded bottom corners
    float radius = 12 * s;
    fillRoundRect(surface, 0, -radius, (float)m_BarRect.w, m_BarRect.h + radius, radius, k_BarBorderColor);
    fillRoundRect(surface, 1 * s, -radius, m_BarRect.w - 2 * s, m_BarRect.h + radius - 1 * s, radius - 1 * s, k_BarColor);
    SDL_UnlockSurface(surface);

    // Title
    if (SDL_Surface* title = TTF_RenderUTF8_Blended(m_Font, k_TitleText, toSdlColor(k_AccentColor))) {
        blitText(surface, title, m_TitleRect.x, (m_BarRect.h - title->h) / 2);
        SDL_FreeSurface(title);
    }

    SDL_LockSurface(surface);

    // Separator between the title and the buttons
    float sepX = (m_TitleRect.x + m_TitleRect.w + m_ButtonRects[0].x) / 2.0f;
    drawSegment(surface, sepX, 12 * s, sepX, m_BarRect.h - 12 * s, 1 * s, k_SeparatorColor);

    float stroke = SDL_max(1.5f, 1.6f * s);

    for (int i = 0; i < ButtonCount; i++) {
        const PixelRect& r = m_ButtonRects[i];

        // Hover / pressed background
        if (i == m_HoverButton) {
            Uint32 bg = (i == ButtonDisconnect) ? k_CloseHover : (i == m_PressedButton ? k_PressColor : k_HoverColor);
            fillRoundRect(surface, (float)r.x, (float)r.y, (float)r.w, (float)r.h, 7 * s, bg);
        }

        // Icon
        float iw = 14 * s;
        float ix = r.x + 12 * s;
        float iy = r.y + (r.h - iw) / 2.0f;

        switch (i) {
        case ButtonMinimize:
            drawSegment(surface, ix + 1 * s, iy + iw * 0.72f, ix + iw - 1 * s, iy + iw * 0.72f, stroke, k_TextColor);
            break;
        case ButtonToggleWindow:
            if (fullScreen) {
                // "Restore" icon: two overlapping windows
                drawRectOutline(surface, ix + 1 * s, iy + 4 * s, iw - 5 * s, iw - 5 * s, stroke, k_TextColor);
                drawSegment(surface, ix + 4 * s, iy + 1 * s, ix + iw - 1 * s, iy + 1 * s, stroke, k_TextColor);
                drawSegment(surface, ix + iw - 1 * s, iy + 1 * s, ix + iw - 1 * s, iy + iw - 4 * s, stroke, k_TextColor);
            }
            else {
                // "Maximize" icon: one window
                drawRectOutline(surface, ix + 1 * s, iy + 1 * s, iw - 2 * s, iw - 2 * s, stroke, k_TextColor);
            }
            break;
        case ButtonDisconnect:
            drawSegment(surface, ix + 2 * s, iy + 2 * s, ix + iw - 2 * s, iy + iw - 2 * s, stroke, k_TextColor);
            drawSegment(surface, ix + iw - 2 * s, iy + 2 * s, ix + 2 * s, iy + iw - 2 * s, stroke, k_TextColor);
            break;
        }

        SDL_UnlockSurface(surface);

        // Label
        if (SDL_Surface* label = TTF_RenderUTF8_Blended(m_Font, buttonLabel(i, fullScreen), toSdlColor(k_TextColor))) {
            blitText(surface, label, (int)(ix + iw + 8 * s), r.y + (r.h - label->h) / 2);
            SDL_FreeSurface(label);
        }

        SDL_LockSurface(surface);
    }

    SDL_UnlockSurface(surface);

    // Copy the bar into the (possibly wider, transparent) overlay image
    SDL_Rect dst = { barOffset, 0, m_BarRect.w, m_BarRect.h };
    SDL_SetSurfaceBlendMode(surface, SDL_BLENDMODE_NONE);
    SDL_BlitSurface(surface, nullptr, full, &dst);
    SDL_FreeSurface(surface);

    // The overlay manager takes ownership of the surface
    m_OverlayManager.setOverlaySurface(Overlay::OverlayToolbar, full);
}

void StreamToolbar::windowToPixels(int x, int y, int& px, int& py) const
{
    px = (int)(x * m_PixelRatio);
    py = (int)(y * m_PixelRatio);
}

bool StreamToolbar::isInTriggerZone(int x, int y) const
{
    if (m_Window == nullptr) {
        return false;
    }

    int winW = 0, winH = 0;
    SDL_GetWindowSize(m_Window, &winW, &winH);

    // Pointer against the top edge, in the middle 40% of the window
    // (or of the main monitor, across all monitors)
    int zoneX = 0, zoneW = winW;
    if (m_HasAnchor) {
        zoneX = m_AnchorX;
        zoneW = m_AnchorW;
    }
    return y <= 1 && x >= zoneX + zoneW * 3 / 10 && x <= zoneX + zoneW * 7 / 10;
}

void StreamToolbar::show()
{
    if (m_Window == nullptr) {
        return;
    }

    updateMetrics();
    m_HoverButton = ButtonNone;
    m_PressedButton = ButtonNone;
    m_Visible = true;

    m_OverlayManager.setOverlayState(Overlay::OverlayToolbar, true);
    render();
}

void StreamToolbar::hide()
{
    if (!m_Visible) {
        return;
    }

    m_Visible = false;
    m_HoverButton = ButtonNone;
    m_PressedButton = ButtonNone;
    m_OverlayManager.setOverlayState(Overlay::OverlayToolbar, false);
}

StreamToolbar::Button StreamToolbar::hitTest(int x, int y) const
{
    if (!m_Visible) {
        return ButtonNone;
    }

    int px, py;
    windowToPixels(x, y, px, py);

    // Button rects are relative to the bar
    px -= m_BarRect.x;
    py -= m_BarRect.y;

    for (int i = 0; i < ButtonCount; i++) {
        const PixelRect& r = m_ButtonRects[i];
        if (px >= r.x && px < r.x + r.w && py >= 0 && py < m_BarRect.h) {
            return (Button)i;
        }
    }

    return ButtonNone;
}

void StreamToolbar::updateHover(int x, int y)
{
    Button hover = hitTest(x, y);
    if (hover != m_HoverButton) {
        m_HoverButton = hover;
        render();
    }
}

bool StreamToolbar::isFarFromBar(int x, int y) const
{
    int px, py;
    windowToPixels(x, y, px, py);

    int margin = m_BarRect.h * 2;
    return py > m_BarRect.y + m_BarRect.h + margin ||
           px < m_BarRect.x - margin ||
           px > m_BarRect.x + m_BarRect.w + margin;
}

bool StreamToolbar::isOverBar(int x, int y) const
{
    if (!m_Visible) {
        return false;
    }

    int px, py;
    windowToPixels(x, y, px, py);
    return px >= m_BarRect.x && px < m_BarRect.x + m_BarRect.w &&
           py >= m_BarRect.y && py < m_BarRect.y + m_BarRect.h;
}

int StreamToolbar::barMiddleY() const
{
    return (int)((m_BarRect.y + m_BarRect.h / 2) / m_PixelRatio);
}
