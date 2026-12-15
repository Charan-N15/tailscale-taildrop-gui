; Inno Setup 6 script for the Windows installer. build.py runs it with:
;   AppVersion, SourceDir (the built app folder), OutputDir, OutputName, IconFile
; Installs for the current user only (no admin prompt), into %LOCALAPPDATA%\Programs.

#define AppName "Taildrop GUI Sender"
#define AppExe "Taildrop GUI Sender.exe"

[Setup]
; Never change AppId: it is how a new version finds the installed one.
AppId={{A648A788-97C9-4B40-880D-11BD02DE53F0}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Charan Nemarugommula
AppPublisherURL=https://github.com/Charan-N15/tailscale-taildrop-gui
VersionInfoVersion={#AppVersion}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename={#OutputName}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; Close the app if it's running while installing a new version.
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; Files of the old version that the new one may not have.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[Registry]
; Uninstalling removes "Start at login" (the app writes this value itself when the setting is on).
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "{#AppName}"; ValueType: none; Flags: uninsdeletevalue dontcreatekey

[UninstallDelete]
; ...and the Explorer "Send to" shortcut.
Type: files; Name: "{userappdata}\Microsoft\Windows\SendTo\{#AppName}.lnk"
