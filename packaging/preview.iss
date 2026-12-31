; Build from the verified PyInstaller directory. Keep preview data separate.
[Setup]
AppId=EvoQuantDesktopPreview
AppName=EvoQuant Desktop Preview
AppVersion={#BuildVersion}
DefaultDirName={localappdata}\Programs\EvoQuantPreview
DisableDirPage=yes
UsePreviousAppDir=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=EvoQuant-{#BuildVersion}-preview-setup-x64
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
Name: "{userprograms}\EvoQuant Desktop Preview"; Filename: "{app}\EvoQuant.exe"; Parameters: "--workspace ""{localappdata}\EvoQuantPreview\runs"""; WorkingDir: "{app}"
Name: "{userdesktop}\EvoQuant Desktop Preview"; Filename: "{app}\EvoQuant.exe"; Parameters: "--workspace ""{localappdata}\EvoQuantPreview\runs"""; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\EvoQuant.exe"; Parameters: "--workspace ""{localappdata}\EvoQuantPreview\runs"""; Description: "{cm:LaunchProgram,EvoQuant Desktop Preview}"; Flags: nowait postinstall skipifsilent
