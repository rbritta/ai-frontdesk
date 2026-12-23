"""The model's side of a short conversation, for trying the desk with no model:

    ai-frontdesk chat --config examples/clinic --scripted examples/clinic/scripted.py

The desk runs as it would: the documents are searched, the checks run, the team is called. Only the
model's turns are fixed, and they come in this order whatever is typed, so type these (nothing typed is
kept: a rehearsal's store is a temporary one, and the next one starts from nothing):

    what time do you open on Saturday?
    how much is an implant?     (a person's subject: the team is called. /say text answers as the team,
                                 /back gives the conversation back to the agent)
    thanks!
    my gum is bleeding          (a signal: the code calls the team, and the model is not asked)
"""

from ai_frontdesk.testing import ScriptedModel, call, say

model = ScriptedModel(
    [call("route", subject="information"), call("search_info", query="opening hours")],
    [say("On Saturday we're open from 9:00 to 13:00, and Monday to Friday from 8:00 to 18:00.")],
    [call("route", subject="prices")],
    [call("route", subject="other")],
    [say("You're welcome! Write any time.")],
)
