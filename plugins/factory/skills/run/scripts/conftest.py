"""Tests never sit in an in-call wait: `done` re-checks for a producer for FACTORY_WAIT_POLL seconds (240 by default), and every subprocess of a test inherits this."""
import os

os.environ.setdefault("FACTORY_WAIT_POLL", "0")
os.environ.setdefault("FACTORY_HOME", "/nonexistent-factory-home")  # no lead.json: tests never ask a real claude session
