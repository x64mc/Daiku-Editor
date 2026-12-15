@echo off
rem Daiku Editor with the trial of outside-only meshes turned on: chunks more than
rem 8 chunks from the camera (and within Full detail) are drawn with only the faces
rem that can be seen from outside the ground. The window title shows
rem [DAIKU_OUTSIDE_FACES=8] while the trial is on. run.bat starts the editor without it.
setlocal
set "DAIKU_OUTSIDE_FACES=8"
call "%~dp0run.bat"
endlocal
