"""Tests never sit in an in-call wait: `done` re-checks for a producer for FACTORY_WAIT_POLL seconds (240 by default), and every subprocess of a test inherits this."""
import os

os.environ.setdefault("FACTORY_WAIT_POLL", "0")

# The optional Telegram channel must never reach a real bot from a test: an empty config and state home means "not paired" for every subprocess.
import tempfile

_home = tempfile.mkdtemp(prefix="factory-tests-")
os.environ["XDG_CONFIG_HOME"] = os.environ["XDG_STATE_HOME"] = _home
for _k in ("TELEGRAM_API_TOKEN", "TELEGRAM_BOT_TOKEN"):
    os.environ.pop(_k, None)
# Two more locks: a run talks to Telegram only with `.factory/state/telegram-on` (no fixture writes it), the script is a path that does not exist (a test that needs a channel sets its own fake), and the real script does nothing at all.
os.environ["FACTORY_TELEGRAM_SCRIPT"] = os.path.join(_home, "no-such-telegram-script.py")
os.environ["FACTORY_TELEGRAM"] = "off"
