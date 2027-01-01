"""Exit 1 when a network given as an argument overlaps one this machine has a route to."""

import ipaddress
import json
import subprocess
import sys

routes = json.loads(subprocess.run(["ip", "-j", "-4", "route"], capture_output=True, text=True, check=True).stdout)
known = [ipaddress.ip_network(r["dst"], strict=False) for r in routes if r["dst"] != "default"]
bad = [name for name in sys.argv[1:] if any(ipaddress.ip_network(name).overlaps(n) for n in known)]
if bad:
    sys.exit(f"already in use on this machine's network: {', '.join(bad)}")
