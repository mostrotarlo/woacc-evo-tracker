## WOACC EVO & ACC Tracker 16.0.0

- Organize prequalifying across servers with lap limits, best-lap or combined scoring, license-based or manual groups, public standings and optional daily Discord updates.
- Manage driver licenses by Steam ID, configure track thresholds and control web visibility separately for ACC and EVO. Guided setup is available for licenses and prequalifying.
- Schedule all-time community records independently for each simulator. ACC recognizes historical car classes by model when the result lacks a class.
- Customize the community title color, size and alignment with an RGB picker and a home-page preview.
- Updated server tables, session links, live presence handling and four-language documentation.

### Windows upgrade

Extract the entire Windows x64 ZIP to a new permanent folder. Stop and remove the previous Tracker service if installed, then close the old Tracker. Run **UPDATE_WOACC.cmd** before launching the new app. This backs up the shared profile or imports a legacy profile. Keep the old folder until you verify your data. Reinstall the service from the new folder if needed. See chapter 15 of the included manual (IT, EN, FR, ES).

**Security note:** The Windows executables are unsigned PyInstaller builds. Some scanners may produce false positives. Do not ignore warnings or disable protection. Check the SHA-256 checksum and report the engine, detection and filename for review.

[Live demo](https://woacc.zapto.org/tracker/)
