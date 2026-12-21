"""pyharness: a minimal Python-only agent runner for llama.cpp's llama-server.

Modules, in the order a request flows through them:
  __main__  command line: headless, chat or ticket runner
  config    all settings and tuning constants
  agent     the loop: ask the model, run tool calls, repeat
  client    providers (llama-server, OpenRouter), failover, streaming, tool-call parsing
  display   progress lines and the live streaming view
  sandbox   the python tool: a persistent interpreter inside bubblewrap
  worker    the interpreter process itself (runs in the sandbox, not imported)
  context   the conversation, the context budget and compression
  prompts   every text the model sees
  board     the ticket board: stage folders and locks
  runner    the ticket runner: stages, checks, retries, git
"""
__version__ = "0.2.0"
