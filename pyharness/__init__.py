"""pyharness: a minimal Python-only agent runner for llama.cpp's llama-server.

Modules, in the order a request flows through them:
  __main__  command line: headless or chat
  config    all settings and tuning constants
  agent     the loop: ask the model, run tool calls, repeat
  client    llama-server requests, streaming, tool-call parsing (with XML fallback)
  display   progress lines and the live streaming view
  sandbox   the python tool: a persistent interpreter inside bubblewrap
  worker    the interpreter process itself (runs in the sandbox, not imported)
  context   the conversation, the context budget and compression
  prompts   every text the model sees
"""
__version__ = "0.1.0"
