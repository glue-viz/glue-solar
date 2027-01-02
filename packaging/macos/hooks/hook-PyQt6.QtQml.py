from PyInstaller.utils.hooks.qt import add_qt6_dependencies

# As PyInstaller's own hook without Qt's QML modules, Qt Quick 3D's among them, about 70 MB: glue-qt needs QtQuick, which
# needs QtQml, to import, and no package here loads a QML file
hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
