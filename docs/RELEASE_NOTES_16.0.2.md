## WOACC EVO & ACC Tracker 16.0.2

- New Discord session alerts link to both the session and the overall server leaderboard for the same simulator, track and layout.
- New links use the result file fingerprint to find the correct session after reimport. Existing links still work by ID.
- Open the overall leaderboard directly from the session page. Mobile navigation and tables now take up less space.
- UPDATE_WOACC.cmd backs up your profile and database, updates the installed Windows service path and restarts the service. No service is installed if you were not using one.

### Updating
Close the old Tracker window but leave its Windows service installed. Extract the entire Windows x64 ZIP into a new permanent folder. Run UPDATE_WOACC.cmd as the same Windows user, confirm with Y and approve the administrator prompt if requested. Check your history, settings and website before removing the old folder. Keep the backup in upgrade_backups. Do not run both versions at once.

For a fresh installation, extract the entire ZIP and open WOACC Tracker.exe. The manual is included in Italian, English, French and Spanish.

The Windows executables are unsigned PyInstaller builds. Antivirus tools may flag packaged executables heuristically. A warning is not necessarily a false positive: verify the checksum and report any detection with the file name and scanner result before running it.
