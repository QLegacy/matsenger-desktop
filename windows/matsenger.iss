; Inno Setup script for MatSenger Desktop (Windows 10/11)
#ifndef AppVersion
  #define AppVersion "1.0"
#endif

[Setup]
AppId={{8F9D4A7C-5B1E-4E2A-9D3C-6A7B8C9D0E1F}
AppName=MatSenger
AppVersion={#AppVersion}
AppPublisher=MatSenger
AppPublisherURL=https://m.quadlegacy.cyou
DefaultDirName={autopf}\MatSenger
DefaultGroupName=MatSenger
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist-installer
OutputBaseFilename=MatSenger-Setup-{#AppVersion}
SetupIconFile=matsenger.ico
UninstallDisplayIcon={app}\MatSenger.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\MatSenger\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\MatSenger"; Filename: "{app}\MatSenger.exe"
Name: "{group}\{cm:UninstallProgram,MatSenger}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\MatSenger"; Filename: "{app}\MatSenger.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\MatSenger.exe"; Description: "{cm:LaunchProgram,MatSenger}"; Flags: nowait postinstall skipifsilent
