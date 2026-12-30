"""Print a short-lived token to capture in an environment variable; no logs."""
import argparse
import getpass
from common import config, authenticate

p = argparse.ArgumentParser()
p.add_argument("--username", default="mcp-lab")
a = p.parse_args()
s, c = config()
print(authenticate(s, c, a.username, getpass.getpass("Lab password: ")))
