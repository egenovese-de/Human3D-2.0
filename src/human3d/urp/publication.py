"""URP full-resolution surface export and persisted-checkpoint inspection."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os

from ..xp.highpoly_mesh import export, mapped_mesh, write_usd


def export_urp(result,destination):
    destination=Path(destination)
    if destination.suffix.lower()!=".usdz":
        return export(result,destination)
    from pxr import Sdf, UsdUtils
    with mapped_mesh(result) as (vertices,faces), TemporaryDirectory(prefix=".urp-usdz-",dir=destination.parent) as work:
        source=Path(work)/"surface.usdc"
        package=Path(work)/"surface.usdz"
        write_usd(source,vertices,faces)
        if not UsdUtils.CreateNewUsdzPackage(Sdf.AssetPath(str(source)),str(package)):
            raise RuntimeError("USDZ package creation failed.")
        with package.open("rb+") as stream:
            os.fsync(stream.fileno())
        os.replace(package,destination)
