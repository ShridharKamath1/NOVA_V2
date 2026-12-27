"""Offline checks (no API key needed). Run: python smoke_test.py (inside the venv)"""
import tempfile, os
os.environ["ASSISTANT_DATA_DIR"] = tempfile.mkdtemp()

import tools
from memory import Memory
from brain import SentenceSplitter, MAX_TOOL_ROUNDS, MAX_HISTORY

ok = lambda name, cond: print(("PASS  " if cond else "FAIL  ") + name) or cond
results = []

ctx = tools.ToolContext(memory=Memory(), notify=print, set_persona=lambda n: n)
results.append(ok("19 tools registered", len(tools.REGISTRY) == 19))
results.append(ok("calculator 125 x 48 = 6000", tools.run_tool("calculate", {"expression": "125*48"}, ctx) == "6000"))
results.append(ok("calculator rejects unsafe input", "error" in tools.run_tool("calculate", {"expression": "__import__('os')"}, ctx).lower()))

tools.run_tool("remember_fact", {"fact": "Favourite programming language is Python"}, ctx)
reloaded = Memory()  # fresh object reads the saved file, like a backend restart
results.append(ok("memory survives restart", any("Python" in f for f in reloaded.facts)))

sp = SentenceSplitter(min_len=5)
out = sp.feed("Hello there. How are you? Fine") + [sp.flush()]
results.append(ok("sentence splitter", out == ["Hello there.", "How are you?", "Fine"]))
results.append(ok("limits kept (5 tool rounds, 30 history)", (MAX_TOOL_ROUNDS, MAX_HISTORY) == (5, 30)))
print("\nAll passed." if all(results) else "\nSOME CHECKS FAILED.")
