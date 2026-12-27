@echo off
rem freefall.cmd on PATH: the bundled brain's command line, by name in any
rem terminal. Save a key with "freefall keys set openai" (hidden typing),
rem list or remove saved keys, or run other brain commands (doctor, serve).
"%~dp0..\brain\python\python.exe" -I -B -m freefall.cli %*
