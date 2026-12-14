#include "captureprotection.h"

#include <SDL_syswm.h>

#import <AppKit/AppKit.h>

bool CaptureProtection::isSupported()
{
    return true;
}

bool CaptureProtection::apply(SDL_Window* window, bool enabled)
{
    if (window == nullptr) {
        return false;
    }

    SDL_SysWMinfo info;
    SDL_VERSION(&info.version);
    if (!SDL_GetWindowWMInfo(window, &info) || info.subsystem != SDL_SYSWM_COCOA) {
        SDL_LogError(SDL_LOG_CATEGORY_APPLICATION,
                     "Capture protection: unable to get native window: %s",
                     SDL_GetError());
        return false;
    }

    NSWindow* nsWindow = info.info.cocoa.window;
    [nsWindow setSharingType:(enabled ? NSWindowSharingNone : NSWindowSharingReadOnly)];

    SDL_LogInfo(SDL_LOG_CATEGORY_APPLICATION,
                "Capture protection: %s",
                enabled ? "window sharing disabled" : "disabled");
    return true;
}
