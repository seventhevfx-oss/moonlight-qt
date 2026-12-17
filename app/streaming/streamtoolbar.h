#pragma once

// WRC SHIRONO: the stream toolbar.
//
// In full screen there is no title bar, so artists get a small bar at the top
// centre of the stream instead. It appears when the pointer rests against the
// top edge of the screen (middle part) and has three buttons:
//   Minimize | Window / Full screen | Disconnect
// It is drawn into an SDL surface and shown through the overlay system, so it
// is part of the protected stream window (screen-recording protection covers it).

#include <QByteArray>

#include "SDL_compat.h"
#include <SDL_ttf.h>

#include "video/overlaymanager.h"

class StreamToolbar
{
public:
    enum Button {
        ButtonNone = -1,
        ButtonMinimize = 0,
        ButtonToggleWindow,
        ButtonDisconnect,
        ButtonCount
    };

    explicit StreamToolbar(Overlay::OverlayManager& overlayManager);
    ~StreamToolbar();

    void setWindow(SDL_Window* window);

    bool isVisible() const { return m_Visible; }

    // All coordinates below are SDL window coordinates (as in mouse events).

    // True when the pointer is against the top edge, in the middle part of the window
    bool isInTriggerZone(int x, int y) const;

    // Draws the bar and switches its overlay on
    void show();

    // Switches the overlay off
    void hide();

    // Highlights the button under the pointer (redraws only when it changes)
    void updateHover(int x, int y);

    // Which button is under the pointer
    Button hitTest(int x, int y) const;

    // True when the pointer has moved well below the bar (the bar then hides itself)
    bool isFarFromBar(int x, int y) const;

    // True when the pointer is anywhere on the bar (buttons or title)
    bool isOverBar(int x, int y) const;

    // Vertical middle of the bar, in window coordinates
    int barMiddleY() const;

    // Whether the stream is full screen (decides "Window" or "Full screen" on the middle button)
    void setFullScreenState(bool fullScreen) { m_FullScreen = fullScreen; }

    // Centre the bar (and its trigger zone) on part of the window, in window
    // coordinates. Used across all monitors so the bar sits on the main monitor.
    void setAnchor(int x, int width) { m_HasAnchor = width > 0; m_AnchorX = x; m_AnchorW = width; }
    void clearAnchor() { m_HasAnchor = false; }

    void setPressedButton(Button button) { m_PressedButton = button; }
    Button pressedButton() const { return m_PressedButton; }

private:
    struct PixelRect {
        int x, y, w, h;
    };

    void updateMetrics();
    bool ensureFont();
    void layout();
    void render();
    void windowToPixels(int x, int y, int& px, int& py) const;

    Overlay::OverlayManager& m_OverlayManager;
    SDL_Window* m_Window;
    bool m_Visible;
    Button m_HoverButton;
    Button m_PressedButton;
    bool m_FullScreen;
    bool m_HasAnchor;
    int m_AnchorX;
    int m_AnchorW;

    // Size of the drawable area in pixels and pixels per window unit
    int m_PixelWidth;
    float m_PixelRatio;
    float m_UiScale;

    TTF_Font* m_Font;
    int m_FontPixelSize;
    QByteArray m_FallbackFontData;

    // Layout in pixels, relative to the drawable area
    PixelRect m_BarRect;
    PixelRect m_TitleRect;
    PixelRect m_ButtonRects[ButtonCount];
};
