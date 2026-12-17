#pragma once

// WRC SHIRONO: full pen tablet input on Windows artist PCs.
//
// The standard client only sees the pen through SDL's touch events, which carry
// position and pressure. This reads the pen straight from Windows' pointer
// messages (Windows Ink) and sends everything the stream supports:
//   position, pressure, tilt (angle and direction), eraser end, side buttons, hover.
//
// The pen's barrel rotation (Wacom Art Pen twist) cannot be sent: the stream's
// pen event uses its "rotation" field for the tilt direction, and the workstation
// side (Sunshine) has no barrel-rotation value.
//
// Active only on Windows, while the stream has the pointer, and only when the
// workstation accepts pen events.

#include "SDL_compat.h"

class WinPen
{
public:
    // Starts reading the pen for this stream window. Returns false if not available.
    static bool start(SDL_Window* window, int streamWidth, int streamHeight, bool captureActive);

    // Stops reading the pen (safe to call when not started)
    static void stop();

    // True while pen input is being read from Windows directly
    static bool isActive();

    // Called when the stream takes or releases the pointer
    static void setCaptureActive(bool active);
};
