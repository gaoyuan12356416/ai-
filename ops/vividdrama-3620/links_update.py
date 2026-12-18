"""Release and roll back the link export UI over the verified VividDrama baseline."""
import sys

import static_update

static_update.EXPECTED = {
    "vividdrama-library.css": "8d4fd4f1642a7303c2ec926a93054c3493bf5d7842855182e0ba63704d1c3864",
    "vividdrama-library.js": "d111564d296b3d89e93abdc6b5451b14139612ded1c41709221c79a8124f834b",
    "vividdrama-library.html": "bc5ea112c93807b783f07e9a54c40d4cc0b76440c674fa186a796b5b24c4d72d",
}

if __name__ == "__main__":
    static_update.run(sys.argv[1])
