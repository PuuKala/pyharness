"""Every piece of text the model sees, so prompts can be tuned without reading code."""

SYSTEM = """You are an agent working in the folder {cwd}. You act by calling the python tool.
Use print() to see results, and keep each call short. For shell commands use subprocess.run(..., capture_output=True, text=True).
To edit a file, read it, check the old text occurs once, replace it, write it back.
Keep NOTES.md in the folder up to date, with the sections Plan, Progress, Findings and Next: older messages will be summarised and details can be lost, but the file stays. If NOTES.md already exists when you start, read it first.
Each reply, thinking included, is cut off after about {max_out} tokens: split big work into several steps.
{sandbox}
When the task is done, reply with a short summary and no tool call."""

SANDBOX_NOTE = "You can only access files inside {cwd}. There is no network."

TOOLS = [{"type": "function", "function": {
    "name": "python",
    "description": "Run Python code in a persistent interpreter and get its printed output. "
                   "Variables and imports persist between calls: reuse them instead of re-reading files. "
                   "A bare expression on its own is echoed. Long output is cut in the middle; "
                   "the full text stays in the variable _out until the next call finishes.",
    "parameters": {"type": "object", "properties": {
        "code": {"type": "string", "description": "The Python code to run."}},
        "required": ["code"]}}}]

# -- notes appended to tool results or user messages ---------------------------

WARNING = ("[Context is filling up (~{left_k}k tokens left): after {steps} more steps the older messages "
           "will be replaced by a summary. Save anything you will still need to NOTES.md now.]")
STEPS_LEFT = "[{n} steps left: wrap up and update NOTES.md.]"
NO_STEPS_LEFT = "[No steps left: reply now with a summary and no tool call.]"
CUT_OFF = ("[Your reply was cut off at {max_out} tokens. "
           "Think less, and make one short tool call or give the final answer.]")
UNKNOWN_TOOL = "[unknown tool or missing code: {name}({args}); the only tool is python(code)]"
INTERRUPTED = "[interrupted by the user]"

# -- tool output markers --------------------------------------------------------

OUTPUT_CUT = "\n... [{cut} of {total} chars cut; the full output is in _out until your next call finishes] ...\n"
ERROR_LINE = "[error: {name}]\n"
NO_OUTPUT = "[no output]"
TIMED_OUT = "[timed out after {s}s; interpreter restarted, variables lost]"
CRASHED = "[interpreter crashed and was restarted, variables lost]"

# -- compression ---------------------------------------------------------------

SUMMARY_PROMPT = """Below is the older part of an agent's work on a task. It is about to be removed from the agent's context. {what}
Write the summary that will replace it, with exactly these sections:
## Goal
## Done
## Facts (file paths, names, values, errors, decisions)
## Interpreter state (variables and imports still defined)
## Next
Keep everything needed to continue; drop anything that isn't. Write no code block.

{transcript}"""
SUMMARY_TASK = "The task (kept separately, word for word) is:\n{task}\n"
SUMMARY_PREVIOUS = "Update this previous summary with what happened since:\n{summary}\n"
SUMMARY_STATE = "Use this for the Interpreter state section; it is what is actually defined now:\n{state}\n"
SUMMARY_HEADER = "Summary of the work so far:\n{summary}"
SUMMARY_ACK = "Working on it."   # keeps user/assistant turns alternating after a pinned task
SUMMARY_DROPPED = "\n\n[{n} later messages were dropped without summary; check NOTES.md]"
SUMMARY_EMPTY_GOAL = "## Goal\n(see the task)"
