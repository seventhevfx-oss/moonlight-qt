#pragma once

// WRC SHIRONO: dual monitor.
//
// A dual-monitor workstation runs a second Sunshine for its second monitor
// ("screen 2"), on a second IP address, named "<workstation>-screen2". With
// Monitors = Dual, the main stream opens as usual and screen 2 is opened by a
// second WRC SHIRONO process, fullscreen on the artist's second monitor. The
// second process ends when the main stream ends.

#include <QString>
#include <QStringList>

class ComputerManager;
class NvComputer;

namespace DualMonitor
{
    // Suffix of the second screen's name (Sunshine's sunshine_name on screen 2)
    extern const char* const k_Screen2Suffix;

    // Environment variables set on the screen-2 process
    extern const char* const k_EnvScreen2;          // "1" in the screen-2 process
    extern const char* const k_EnvTargetDisplay;    // SDL display index for the screen-2 window

    // True if this process streams a workstation's screen 2
    bool isScreen2Process();

    // SDL display index the screen-2 window should open on, or -1
    int targetDisplay();

    // True if this computer is itself a second screen
    bool isScreen2Computer(const NvComputer* computer);

    // Finds the screen 2 of a workstation among the computers known to this PC:
    // by name ("<name>-screen2"), or failing that by address (same network, last number + 100).
    NvComputer* findScreen2(ComputerManager* manager, NvComputer* primary);

    // The usual screen-2 addresses of a workstation (same network, last number + 100)
    QStringList defaultScreen2Addresses(NvComputer* primary);
}
