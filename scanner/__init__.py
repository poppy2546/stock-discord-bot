import os
import sys
import shutil
import tempfile
import warnings

# Safe standard output configuration (supports pythonw and UTF-8 on Windows)
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

# Fix curl_cffi / certifi bug with non-ASCII paths on Windows
try:
    import certifi
    ca_path = certifi.where()
    temp_ca = os.path.join(tempfile.gettempdir(), "cacert.pem")
    if not os.path.exists(temp_ca) or os.path.getsize(temp_ca) != os.path.getsize(ca_path):
        shutil.copyfile(ca_path, temp_ca)
    os.environ["CURL_CA_BUNDLE"] = temp_ca
    os.environ["SSL_CERT_FILE"] = temp_ca
except Exception:
    pass

warnings.filterwarnings("ignore", message=".*inplace.*")
