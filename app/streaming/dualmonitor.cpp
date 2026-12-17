#include "dualmonitor.h"

#include "backend/computermanager.h"
#include "backend/nvcomputer.h"

#include <QHostAddress>
#include <QReadLocker>

namespace DualMonitor
{

const char* const k_Screen2Suffix = "-screen2";
const char* const k_EnvScreen2 = "WRC_SHIRONO_SCREEN2";
const char* const k_EnvTargetDisplay = "WRC_SHIRONO_TARGET_DISPLAY";

bool isScreen2Process()
{
    return qEnvironmentVariableIntValue(k_EnvScreen2) == 1;
}

int targetDisplay()
{
    bool ok = false;
    int index = qEnvironmentVariableIntValue(k_EnvTargetDisplay, &ok);
    return ok ? index : -1;
}

bool isScreen2Computer(const NvComputer* computer)
{
    if (computer == nullptr) {
        return false;
    }
    QReadLocker lock(&computer->lock);
    return computer->name.endsWith(k_Screen2Suffix, Qt::CaseInsensitive);
}

// 192.168.2.11 -> 192.168.2.111 (the default chosen by Setup-DualMonitor.ps1)
static QString defaultScreen2Address(const QString& address)
{
    QHostAddress ip(address);
    if (ip.protocol() != QAbstractSocket::IPv4Protocol) {
        return QString();
    }
    quint32 v4 = ip.toIPv4Address();
    quint32 last = v4 & 0xFF;
    if (last + 100 > 254) {
        return QString();
    }
    return QHostAddress((v4 & 0xFFFFFF00) | (last + 100)).toString();
}

NvComputer* findScreen2(ComputerManager* manager, NvComputer* primary)
{
    if (manager == nullptr || primary == nullptr || isScreen2Computer(primary)) {
        return nullptr;
    }

    QString wantedName;
    {
        QReadLocker lock(&primary->lock);
        wantedName = primary->name + k_Screen2Suffix;
    }

    QStringList wantedAddresses = defaultScreen2Addresses(primary);

    const auto computers = manager->getComputers();

    // By name first: Setup-DualMonitor.ps1 names screen 2 "<COMPUTERNAME>-screen2"
    for (NvComputer* computer : computers) {
        QReadLocker lock(&computer->lock);
        if (computer->name.compare(wantedName, Qt::CaseInsensitive) == 0) {
            return computer;
        }
    }

    // Then by the default second address
    for (NvComputer* computer : computers) {
        if (computer == primary) {
            continue;
        }
        for (const NvAddress& addr : computer->uniqueAddresses()) {
            if (wantedAddresses.contains(addr.address())) {
                return computer;
            }
        }
    }

    return nullptr;
}

QStringList defaultScreen2Addresses(NvComputer* primary)
{
    // (uniqueAddresses() takes the computer's lock itself)
    QStringList addresses;
    if (primary == nullptr) {
        return addresses;
    }
    for (const NvAddress& addr : primary->uniqueAddresses()) {
        QString candidate = defaultScreen2Address(addr.address());
        if (!candidate.isEmpty() && !addresses.contains(candidate)) {
            addresses.append(candidate);
        }
    }
    return addresses;
}

}
