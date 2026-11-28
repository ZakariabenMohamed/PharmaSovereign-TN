"""Imported first by the Django test modules: isolates the agent from real infrastructure (Week 3)."""
import os
import tempfile

os.environ["WEB3_RPC_URL"] = ""                      # embedded EVM (identical bytecode to Anvil)
os.environ["LLM_PROVIDER"] = "offline"               # deterministic planner, no network
os.environ["CHECKPOINTER"] = "sqlite"
os.environ.setdefault("AGENT_CHECKPOINT_DB", os.path.join(tempfile.mkdtemp(prefix="tuni-cp-"), "cp.sqlite3"))
os.environ["AGENT_AUTOSTART"] = "0"
