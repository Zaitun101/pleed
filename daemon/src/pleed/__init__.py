"""pleed: per-participant call transcription daemon."""

__version__ = "0.1.1"
PROTOCOL_VERSION = 1

# Pinned Chrome extension id, derived from the public key in extension/key.pub.txt (the build
# puts that key in the Chrome manifest). tests/test_extension_id.py checks the two agree.
CHROME_EXTENSION_ID = "cnokcjdnaaajcbamnobojkeecjhgoikg"
# The id the Chrome Web Store gave the extension (the store keeps its own key, so it differs).
CHROME_STORE_EXTENSION_ID = "jnpkgbafoigdbcekfmcpllmlhaiapoff"
# Chrome extensions the daemon talks to: the unpacked build `pleed setup` copies, and the store's.
CHROME_EXTENSION_IDS = (CHROME_EXTENSION_ID, CHROME_STORE_EXTENSION_ID)
