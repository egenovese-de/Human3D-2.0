"""Geometry-only triangular OBJ validation and export for the XP provider."""

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components


def read_native(path):
    vertices, faces = [], []
    with path.open(encoding="ascii") as stream:
        for line in stream:
            fields = line.split()
            if not fields or fields[0].startswith("#"):
                continue
            if fields[0] == "v" and len(fields) == 4:
                vertices.append(tuple(map(float, fields[1:])))
            elif fields[0] == "f" and len(fields) == 4:
                faces.append(tuple(int(index) - 1 for index in fields[1:]))
            else:
                raise ValueError("Unsupported native OBJ attributes or face type.")
    if not vertices or not faces:
        raise ValueError("XP produced an empty mesh.")
    return np.asarray(vertices, dtype=np.float64), np.asarray(faces, dtype=np.int64)


def inspect(vertices, faces):
    invalid = (faces < 0).any(axis=1) | (faces >= len(vertices)).any(axis=1)
    finite = np.isfinite(vertices).all(axis=1)
    valid = faces[~invalid]
    bad_coordinates = ~finite[valid].all(axis=1)
    valid = valid[~bad_coordinates]
    points = vertices[valid]
    crosses = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
    area = np.linalg.norm(crosses, axis=1)
    useful = np.isfinite(area) & (area > 1e-14)
    valid, crosses = valid[useful], crosses[useful]
    if not len(valid):
        raise ValueError("XP produced no finite, nondegenerate triangles.")
    used, indices = np.unique(valid, return_inverse=True)
    valid = indices.reshape(-1, 3)
    coords = vertices[used]
    edges = np.sort(valid[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
    edges, counts = np.unique(edges, axis=0, return_counts=True)
    graph = coo_matrix((np.ones(len(edges), dtype=bool), edges.T), shape=(len(coords), len(coords)))
    components, labels = connected_components(graph, directed=False)
    vertex_normals = np.zeros_like(coords)
    for corner in valid.T:
        np.add.at(vertex_normals, corner, crosses)
    lengths = np.linalg.norm(vertex_normals, axis=1)
    np.divide(vertex_normals, lengths[:, None], out=vertex_normals, where=lengths[:, None] > 0)
    diagnostics = {
        "raw_vertices": len(vertices), "raw_faces": len(faces),
        "vertices": len(coords), "faces": len(valid),
        "nonfinite_vertices": int((~finite).sum()), "invalid_index_faces": int(invalid.sum()),
        "nonfinite_coordinate_faces": int(bad_coordinates.sum()),
        "degenerate_or_nonfinite_area_faces": int((~useful).sum()),
        "unreferenced_vertices_removed": len(vertices) - len(coords),
        "component_count": components, "largest_components_vertices": sorted(np.bincount(labels).tolist(), reverse=True)[:10],
        "boundary_edges": int((counts == 1).sum()), "nonmanifold_edges": int((counts > 2).sum()),
        "normals": "area-weighted vertex normals", "zero_vertex_normals": int((lengths == 0).sum()),
        "bounds": [coords.min(axis=0).tolist(), coords.max(axis=0).tolist()],
        "maximum_retained_vertex_displacement": 0.0, "units": "native normalized units",
        "uv_layers": 0, "textures": 0, "materials": 0,
    }
    return coords, valid, vertex_normals, diagnostics


def write_obj(path, vertices, faces, normals):
    with path.open("w", encoding="ascii", newline="\n") as stream:
        stream.write("# Human3D XP | Y up, Z forward, native scale unknown\n")
        np.savetxt(stream, vertices, fmt="v %.9g %.9g %.9g")
        np.savetxt(stream, normals, fmt="vn %.9g %.9g %.9g")
        np.savetxt(stream, np.repeat(faces + 1, 2, axis=1), fmt="f %d//%d %d//%d %d//%d")
