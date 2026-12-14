"""Example plugin: a transport that appends each consent change to a file.
Enable with:  HDP_PLUGINS=examples.log_transport   (run from the project root)
Then add a system in the console with transport 'logfile'. Settings come from config.get(), so a real
plugin keeps its credentials in environment variables or .env, never in code."""
import json

from hospitalconsent import config
from hospitalconsent.transports import register_transport


def send(system, event, body, client):
    path = config.get("HDP_PLUGIN_LOGFILE_PATH", "consent-changes.log")
    with open(path, "a") as f:
        f.write(json.dumps({"system": system["name"], **event}) + "\n")


register_transport("logfile", send)
