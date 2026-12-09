#!/bin/sh
# Double-click to play ShootIt on a Mac. Needs Python from python.org (its Tk supports see-through windows).
cd "$(dirname "$0")"
PY=$(ls -d /Library/Frameworks/Python.framework/Versions/3.*/bin/python3 2>/dev/null | sort -V | tail -1)
exec "${PY:-python3}" shootit.pyw
