"""Usa os dados do GDAL e do PROJ que vêm com o próprio pacote GDAL.

Outros programas (PostgreSQL/PostGIS, QGIS) definem PROJ_LIB e GDAL_DATA no
Windows. Essas pastas podem ser de outra versão e impedir a leitura dos
sistemas de coordenadas. Em instalações sem dados próprios, como o Conda,
nada é alterado.
"""

from __future__ import annotations

from pathlib import Path


def use_bundled_data() -> bool:
    try:
        import osgeo
        from osgeo import gdal, osr
    except ImportError:
        return False
    data = Path(osgeo.__file__).parent / "data"
    if (data / "gdal").is_dir():
        gdal.SetConfigOption("GDAL_DATA", str(data / "gdal"))
    if not (data / "proj" / "proj.db").is_file():
        return False
    osr.SetPROJSearchPaths([str(data / "proj")])
    return True


use_bundled_data()
