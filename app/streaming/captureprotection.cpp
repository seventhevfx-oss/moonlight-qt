#include "captureprotection.h"

#include <QtGlobal>

// The macOS implementation lives in captureprotection_mac.mm
#ifndef Q_OS_DARWIN

#include <SDL_syswm.h>

#ifdef Q_OS_WIN32
#include <Windows.h>

// Defined in the Windows 10 2004 SDK; define it ourselves for older SDKs.
#ifndef WDA_EXCLUDEFROMCAPTURE
#define WDA_EXCLUDEFROMCAPTURE 0x00000011
#endif
#endif

bool CaptureProtection::isSupported()
{
#ifdef Q_OS_WIN32
    return true;
#else
    return false;
#endif
}

bool CaptureProtection::apply(SDL_Window* window, bool enabled)
{
    if (window == nullptr) {
        return false;
    }

#ifdef Q_OS_WIN32
    SDL_SysWMinfo info;
    SDL_VERSION(&info.version);
    if (!SDL_GetWindowWMInfo(window, &info) || info.subsystem != SDL_SYSWM_WINDOWS) {
        SDL_LogError(SDL_LOG_CATEGORY_APPLICATION,
                     "Capture protection: unable to get native window: %s",
                     SDL_GetError());
        return false;
    }

    HWND hwnd = info.info.win.window;

    if (!enabled) {
        if (!SetWindowDisplayAffinity(hwnd, WDA_NONE)) {
            SDL_LogWarn(SDL_LOG_CATEGORY_APPLICATION,
                        "Capture protection: SetWindowDisplayAffinity(WDA_NONE) failed: %lu",
                        GetLastError());
            return false;
        }
        SDL_LogInfo(SDL_LOG_CATEGORY_APPLICATION, "Capture protection: disabled");
        return true;
    }

    if (SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)) {
        SDL_LogInfo(SDL_LOG_CATEGORY_APPLICATION,
                    "Capture protection: window excluded from capture");
        return true;
    }

    // WDA_EXCLUDEFROMCAPTURE needs Windows 10 2004 or later. On older builds,
    // WDA_MONITOR still works: captures show a black rectangle instead.
    DWORD excludeError = GetLastError();
    if (SetWindowDisplayAffinity(hwnd, WDA_MONITOR)) {
        SDL_LogWarn(SDL_LOG_CATEGORY_APPLICATION,
                    "Capture protection: WDA_EXCLUDEFROMCAPTURE failed (%lu); "
                    "using WDA_MONITOR (window captures as black)",
                    excludeError);
        return true;
    }

    SDL_LogError(SDL_LOG_CATEGORY_APPLICATION,
                 "Capture protection: SetWindowDisplayAffinity failed: %lu",
                 GetLastError());
    return false;
#else
    if (enabled) {
        SDL_LogWarn(SDL_LOG_CATEGORY_APPLICATION,
                    "Capture protection: not supported on this platform");
    }
    return false;
#endif
}

#endif // !Q_OS_DARWIN
