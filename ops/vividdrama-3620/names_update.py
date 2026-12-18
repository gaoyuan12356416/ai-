"""Deploy unified episode names over 7fd77ead, publishing the HTML entry point last."""
import sys

import static_update

static_update.EXPECTED = {
    "vividdrama-transfer.js": "9196d18e06485d92fdba06f872c8cda849d47d7a4c67d832d01def6b88804cbe",
    "vividdrama-library.js": "0f8e04fb5f7c2498142678b70987a6cc20e391e8b2f464ff7b217fa8dcf1047c",
    "vividdrama-library.html": "02dfb375bdd37534c4e0370600fb9320f31124b0d169f91ad0d4a99be39cf946",
}

if __name__ == "__main__":
    static_update.run(sys.argv[1])
