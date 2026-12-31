; Build from the verified PyInstaller directory. Keep installed data separate.
[Setup]
AppId=EvoQuantDesktop
AppName=EvoQuant
AppVersion={#BuildVersion}
DefaultDirName={localappdata}\Programs\EvoQuant
DisableDirPage=yes
UsePreviousAppDir=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=EvoQuant-{#BuildVersion}-setup-x64
SetupIconFile=..\assets\brand\project-icon.ico
UninstallDisplayIcon={app}\EvoQuant.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Files]
Source: "..\dist\EvoQuant\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Icons]
Name: "{userprograms}\EvoQuant"; Filename: "{app}\EvoQuant.exe"; Parameters: "--workspace ""{localappdata}\EvoQuant\runs"""; WorkingDir: "{app}"
Name: "{userdesktop}\EvoQuant"; Filename: "{app}\EvoQuant.exe"; Parameters: "--workspace ""{localappdata}\EvoQuant\runs"""; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\EvoQuant.exe"; Parameters: "--workspace ""{localappdata}\EvoQuant\runs"""; Description: "{cm:LaunchProgram,EvoQuant}"; Flags: nowait postinstall skipifsilent
