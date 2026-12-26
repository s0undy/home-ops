#!/usr/bin/python3
"""TrueNAS "shell" ACME DNS authenticator for Hostup.

TrueNAS runs it as:

	hostup-dns.py set|unset <domain> <record name> <record value>

The API key is read from the file hostup-api-key next to this script.

TrueNAS ignores both the output and the exit code, so everything is also
logged to syslog: journalctl -t hostup-dns
"""
import json
import sys
import syslog
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://cloud.hostup.se/api/v2"
KEY_FILE = Path(__file__).resolve().parent / "hostup-api-key"


def log(message, level=syslog.LOG_INFO):
	syslog.syslog(level, message)
	print(message, file=sys.stderr)


def request(method, path, body=None):
	req = urllib.request.Request(
		API + path,
		method=method,
		data=json.dumps(body).encode() if body else None,
		headers={
			"Authorization": f"Bearer {KEY_FILE.read_text().strip()}",
			"Accept": "application/json",
			"Content-Type": "application/json",
			"User-Agent": "truenas-hostup-dns",
		},
	)
	try:
		with urllib.request.urlopen(req, timeout=10) as resp:
			data = resp.read()
	except urllib.error.HTTPError as e:
		detail = e.read(500).decode(errors="replace")
		raise RuntimeError(f"{method} {path}: {e.code} {detail}") from e
	return json.loads(data) if data else None


def find_zone(name):
	"""Return the ID and name of the closest zone that contains name."""
	labels = name.split(".")
	for i in range(1, len(labels) - 1):
		zone = ".".join(labels[i:])
		query = urllib.parse.urlencode({"name": zone})
		found = request("GET", f"/dns-zones?{query}")["data"]
		if found:
			return found[0]["id"], zone
	raise RuntimeError(f"no zone for {name}, can the API key see it?")


def main():
	# Not argparse: a record value can start with a dash.
	action, _domain, name, value = sys.argv[1:]
	if action not in ("set", "unset"):
		raise ValueError(f"unknown action {action}")
	name = name.rstrip(".").lower()
	zone_id, zone = find_zone(name)
	records = f"/dns-zones/{zone_id}/records"

	if action == "set":
		request("POST", records, {
			"type": "TXT",
			"name": name.removesuffix(f".{zone}"),
			"value": value,
			"ttl": 60,
		})
		log(f"created TXT {name}")
		return

	query = urllib.parse.urlencode({"type": "TXT", "name": name})
	for record in request("GET", f"{records}?{query}")["records"]:
		if record["value"] == value:
			request("DELETE", f"{records}/{record['id']}")
			log(f"deleted TXT {name}")


if __name__ == "__main__":
	syslog.openlog("hostup-dns")
	try:
		main()
	except Exception as e:
		log(f"{' '.join(sys.argv[1:4])} failed: {e}", syslog.LOG_ERR)
		sys.exit(1)
