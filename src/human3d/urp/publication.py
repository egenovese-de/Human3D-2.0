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
        details=result.metadata.get("diagnostics",{})
        if details.get("atlas_reference_kind"):
            credit=("BodyParts3D, Copyright (c) The Database Center for Life Science. "
                    "Licensed CC BY-SA 2.1 Japan: https://creativecommons.org/licenses/by-sa/2.1/jp/. "
                    "Source: https://github.com/Kevin-Mattheus-Moerman/BodyParts3D/tree/"
                    +details["anatomical_atlas_revision"]+"/assets/BodyParts3D_data. "
                    "Modified by vertex clustering and subject-relative reference placement; not measured anatomy.")
            write_usd(source,vertices,faces,attribution=credit)
        else:
            write_usd(source,vertices,faces)
        if not UsdUtils.CreateNewUsdzPackage(Sdf.AssetPath(str(source)),str(package)):
            raise RuntimeError("USDZ package creation failed.")
        with package.open("rb+") as stream:
            os.fsync(stream.fileno())
        os.replace(package,destination)
