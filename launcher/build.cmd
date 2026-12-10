@echo off
rem Builds ..\dexter.exe from dexter.asm with MASM and the linker of Visual Studio. Nothing else is linked in.
setlocal
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" (echo Visual Studio is not installed: no vswhere.exe & exit /b 1)
for /f "usebackq delims=" %%i in (`"%VSWHERE%" -latest -products * -property installationPath`) do set "VS=%%i"
if not defined VS (echo vswhere found no Visual Studio & exit /b 1)
set "PATH=%PATH%;%ProgramFiles(x86)%\Microsoft Visual Studio\Installer"
call "%VS%\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 1
cd /d "%~dp0"
ml64 /nologo /c /Fo dexter.obj dexter.asm || exit /b 1
link /nologo /Brepro /entry:main /subsystem:console /nodefaultlib /opt:ref /out:..\dexter.exe dexter.obj kernel32.lib || exit /b 1
del dexter.obj
echo built ..\dexter.exe
