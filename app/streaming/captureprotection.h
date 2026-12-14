#pragma once

// WRC SHIRONO: screenshot / screen-recording protection for the stream window.
//
// Windows 10 2004+ : SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE). The window
//                    disappears from screenshots, the Snipping Tool, OBS, Teams/Zoom
//                    screen share, etc. Older Windows falls back to WDA_MONITOR
//                    (window is captured as solid black).
// macOS            : NSWindow.sharingType = NSWindowSharingNone. Honoured by the
//                    legacy CGWindow capture APIs; newer ScreenCaptureKit-based tools
//                    on recent macOS releases may ignore it.
// Linux            : No OS mechanism exists (X11 lets any client read the screen),
//                    so this is a no-op and isSupported() returns false.
//
// No platform can stop someone photographing the screen with a phone. Treat this
// as a deterrent that removes the easy paths, not as a guarantee.

#include "SDL_compat.h"

namespace CaptureProtection {

// True if this platform has an OS mechanism for excluding a window from capture.
bool isSupported();

// Enables or disables capture exclusion on the window. Must be called again
// whenever SDL may have recreated the native window (e.g. after a decoder reset).
// Returns true if the requested state was applied.
bool apply(SDL_Window* window, bool enabled);

}
