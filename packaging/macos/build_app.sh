#!/bin/bash
# Build Glue Solar.app and Glue Solar.dmg, which holds it beside a link to /Applications and a note on opening it, in
# dist/ beside this script, with the active environment's PyInstaller (MACOS_APP.rst on the plan branch)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
rm -rf "$here/build" "$here/dist"
# from here, which holds no glue_solar/: python -m puts the folder it runs in first on sys.path, so from the checkout
# the app would take the checkout's glue_solar/ in place of the installed one
cd "$here"
python -m PyInstaller --noconfirm --workpath "$here/build" --distpath "$here/dist/app" "$here/glue_solar.spec"
rm -rf "$here/dist/app/glue-solar"  # the folder the app holds
# conda writes the environment's path into its libraries: one in the home folder would share the user's name
if grep -rlF "$HOME" "$here/dist/app"; then
    echo "The files above hold $HOME: build in an environment outside it" >&2
    exit 1
fi
ln -s /Applications "$here/dist/app/Applications"
cp "$here/Read me first.txt" "$here/dist/app"
hdiutil create -volname "Glue Solar" -srcfolder "$here/dist/app" -format UDZO "$here/dist/Glue Solar.dmg"
