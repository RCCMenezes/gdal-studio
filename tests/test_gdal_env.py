import os
from pathlib import Path
import subprocess
import sys


def test_coordinate_systems_work_with_foreign_proj_lib(tmp_path: Path):
    """Uma base PROJ de outro programa não pode impedir o arranque."""
    (tmp_path / "proj.db").write_bytes(b"")
    code = (
        "import gdal_env\n"
        "from osgeo import osr\n"
        "import osgeo, pathlib, sys\n"
        "if not (pathlib.Path(osgeo.__file__).parent / 'data/proj/proj.db').is_file(): sys.exit(0)\n"
        "osr.UseExceptions(); s = osr.SpatialReference(); s.ImportFromEPSG(3763)\n"
        "assert s.GetAuthorityCode(None) == '3763'\n"
    )
    environment = {**os.environ, "PROJ_LIB": str(tmp_path), "GDAL_DATA": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).parent.parent,
        env=environment,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
