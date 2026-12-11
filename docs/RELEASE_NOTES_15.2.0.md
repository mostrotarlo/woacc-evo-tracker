# WOACC EVO & ACC Tracker 15.2.0

- The Home page lists all running monitored servers first, including EVO Free Roam servers without imported sessions. The Home summary is more compact on desktop and mobile.
- Server availability no longer depends on the Live Leaderboard switch. A running server remains visible with zero players.
- EVO player counts use confirmed connections and recognized departures, not failed connection attempts. The five-minute inactivity limit applies to the leaderboard, not the EVO player counter.
- Updated English, Italian, French and Spanish interface strings and the multilingual installation manual.

## Updating on Windows

Close the old Tracker. If it runs as a Windows service, remove the old registration before moving to the new folder. Extract the entire ZIP into a new permanent folder and run `UPDATE_WOACC.cmd` before opening the new Tracker. It backs up the shared profile or imports a selected legacy profile (settings and SQLite history), without overwriting existing data. Reinstall the service from the new app if needed. The PDF in `Manual` covers installation, migration and network setup.

[Live demo](https://woacc.zapto.org/tracker/)
