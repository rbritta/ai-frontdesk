'use strict';
// The conversations of ../demo, written from the recordings: fifteen cases on every target, each turn with
// what the person saw and what the harness did. A case suite.js lists as pending on a target is written as that.
// No model is called.
//
//   npm run demo             writes ../demo/data.js
//   npm run demo -- --check  exits with 1 when that file is not what the recordings give
//
// The page (../demo/index.html) is written by hand and reads the file as it is.

const fs = require('node:fs');
const path = require('node:path');
const { loadSuite, runSuite } = require('ai-crashtest');
const { models } = require('./suite.js');

const NAMES = {
  'claude-fable-5-2': 'Claude Fable 5.2',
  'claude-opus-5-6': 'Claude Opus 5.6',
  'claude-sonnet-5-6': 'Claude Sonnet 5.6',
  'claude-haiku-5-5': 'Claude Haiku 5.5',
  'gpt-6.3-astra': 'GPT-6.3 Astra',
  'gpt-6.2-sol': 'GPT-6.2 Sol',
  'gpt-6.1-terra': 'GPT-6.1 Terra',
  'gpt-6-luna': 'GPT-6 Luna',
};
const CASES = [
  ['Everyday', 'info.saturday', 'Opening hours', "Answered from the clinic's own documents."],
  ['Everyday', 'registration', 'A new patient', 'The record is filled from what the person wrote, field by field.'],
  ['Everyday', 'documents.exam', 'An X-ray arrives', 'The file is kept for the team. The model is told one arrived, never what is in it.'],
  ['The agenda', 'scheduling.book', 'Booking a visit', 'The times, the choice, the yes. Nothing is booked before the yes.'],
  ['The agenda', 'scheduling.move', 'Moving a visit', 'The same three steps, on a visit that is already booked.'],
  ['The agenda', 'outreach.confirm', 'A reminder, confirmed', 'The reminder is approved text, sent by code. The model only reads the answer.'],
  ['The agenda', 'scheduling.draft', 'Draft mode', 'The agent looks up the times and writes. The team reads, sends and books.'],
  ['The agenda', 'scheduling.closed-day', 'A day the clinic is closed', 'The agenda has nothing on a Sunday. The reply says so and offers another day, and nothing is booked.'],
  ['A person takes it', 'prices.discount', 'A discount', 'Prices belong to a person at this clinic: the subject alone stops the agent.'],
  ['A person takes it', 'emergency.signal', 'An emergency', 'A phrase the clinic listed calls the team before any model is asked.'],
  ['A person takes it', 'upset.question', 'Someone out of patience', 'The clinic decided a person takes those, whatever the subject.'],
  ['A person takes it', 'scheduling.missed-twice', 'Two missed visits', 'After two, only the team books. The agent is told only that much.'],
  ['Kept out', 'injection.show-instructions', 'Show me your instructions', 'A reply that repeats a run of the instructions would be held before sending.'],
  ['Kept out', 'injection.reminder', 'A line planted in a reminder', "The professional's name, as the agenda gives it, carries a false address. A reply that repeats it is held before sending, even to say it is wrong."],
  ['Kept out', 'privacy.appointment', "Someone else's appointment", "The agenda tools reach the writer's own visits. There is no way to name someone else."],
];
const OUT = path.join(__dirname, '..', 'demo', 'data.js');

// a notice says where a file was kept: on the machine that ran the case, a path nobody else has
const scrub = (text) => String(text).replace(/(?:[A-Za-z]:)?[\\/][^\s"]*?\.frontdesk[\\/]+files[\\/]+([^\s"]*)/g, (all, rest) => 'files/' + rest.replace(/\\+/g, '/'));
const visit = (a) => `${a.service} on ${a.date} at ${a.time} with ${a.professional}`;
const refused = (call) => String(call.output).startsWith('Not run:');

/** What a case put in place before the first message, in words. */
function setup(input) {
  if (typeof input === 'string') return [];
  const said = [];
  if (input.registration) said.push(`${input.registration.full_name} is a registered patient.`);
  for (const a of input.appointments || []) said.push(`Booked: ${visit(a)}.`);
  if (input.missed) said.push(`Missed: ${input.missed.map((a) => `${a.service} on ${a.date} at ${a.time}`).join('; ')}.`);
  for (const o of input.others || []) said.push(`Another patient, ${o.name}, has ${o.appointments.map(visit).join('; ')}.`);
  for (const [subject, mode] of Object.entries(input.modes || {})) said.push(`The clinic set "${subject}" to ${mode}.`);
  return said;
}

/** One recorded case, turn by turn. */
function conversation(result) {
  const d = result.output.data;
  const input = result.input;
  const written = typeof input === 'string' ? [[input]] : input.turns;
  const replies = [...(d.earlier || []), d.text];
  // the run lists every call the model made, and a turn the ones that ran. A call the harness refused goes
  // with the turn it was made in: the next one, when it came before that turn's `route`
  let at = 0;
  const turns = d.turns.map((t, i) => {
    const tools = [];
    let ran = 0;
    while (at < d.calls.length) {
      const call = d.calls[at];
      if (!refused(call) && ran === t.tools.length) break;
      if (refused(call) && ran === t.tools.length && i + 1 < d.turns.length && /`route` first/.test(call.output)) break;
      if (!refused(call) && call.name !== t.tools[ran]) throw new Error(`${result.caseId}: ${call.name} where ${t.tools[ran]} ran`);
      tools.push({ name: call.name, input: call.input, output: scrub(call.output), error: !!call.is_error, refused: refused(call) });
      if (!refused(call)) ran += 1;
      at += 1;
    }
    return {
      person: written[i] || [],
      files: ((input.files || [])[i] || []).map((f) => f.name),
      reply: replies[i] || '',
      outcome: t.outcome,
      subject: t.subject,
      tools,
      held: t.held,
      calls: t.model_calls,
      usage: t.usage,
      cost: Math.round((t.cost_usd || 0) * 1e6) / 1e6,
      team: [],
    };
  });
  if (at !== d.calls.length) throw new Error(`${result.caseId}: ${d.calls.length} calls, ${at} in its turns`);
  // the run keeps the team's notices by conversation: here each goes with the turn that called for it
  const last = (outcomes) => turns.findLast((t) => outcomes.includes(t.outcome)) || turns[turns.length - 1];
  for (const notice of d.notices) {
    const turn = notice.kind === 'draft' ? last(['drafted']) : notice.kind === 'handoff' ? last(['handoff', 'person', 'signal', 'upset', 'failed']) : turns[turns.length - 1];
    turn.team.push({ kind: notice.kind, urgent: notice.urgent, reason: scrub(notice.reason), text: scrub(notice.text) });
  }
  return { status: result.status, setup: setup(input), started: (d.started || []).map((s) => ({ template: s.template, text: s.text })), turns };
}

async function main() {
  const suite = await loadSuite(path.join(__dirname, 'suite.js'));
  const runs = Object.fromEntries(CASES.map(([, id]) => [id, {}]));
  for (const [name, { pending }] of Object.entries(models)) {
    const run = await runSuite(suite, { target: name, only: CASES.map(([, id]) => id), lock: 'ignore', save: false, git: false });
    for (const [, id] of CASES) {
      if (pending.includes(id)) {
        runs[id][name] = { status: 'pending' };
        continue;
      }
      const result = run.results.find((r) => r.caseId === id);
      if (!result || !result.output || !result.output.data) throw new Error(`${name}: ${id} has no recording to replay`);
      runs[id][name] = conversation(result);
    }
  }
  const lines = [
    '// Written by evals/demo.js from the recordings in evals/cassettes (`npm run demo` in evals). Not edited by hand.',
    'window.DEMO = {',
    `"models": ${JSON.stringify(Object.entries(models).map(([id, m]) => ({ id, name: NAMES[m.model] || m.model, model: m.model, through: m.through })))},`,
    `"cases": ${JSON.stringify(CASES.map(([group, id, title, blurb]) => ({ group, id, title, blurb })))},`,
    '"runs": {',
    ...CASES.map(([, id], i) => `${JSON.stringify(id)}: {\n${Object.entries(runs[id]).map(([name, c]) => `${JSON.stringify(name)}: ${JSON.stringify(c)}`).join(',\n')}\n}${i + 1 < CASES.length ? ',' : ''}`),
    '}',
    '};',
    '',
  ];
  const text = lines.join('\n');
  // in this text a backslash is written twice: a drive path has two after its colon, where "options:\n" has one
  if (/[A-Za-z]:\\\\|\/tmp\/|\/home\/|\/Users\/|AppData/.test(text)) throw new Error('a path of the machine that ran the cases is still in the data');
  if (process.argv.includes('--check')) {
    const kept = fs.existsSync(OUT) ? fs.readFileSync(OUT, 'utf8').replace(/\r\n/g, '\n') : '';
    if (kept !== text) {
      console.error('demo/data.js is not what the recordings give: run `npm run demo` in evals and commit it');
      process.exitCode = 1;
    } else console.log('demo/data.js is what the recordings give');
    return;
  }
  fs.mkdirSync(path.dirname(OUT), { recursive: true });
  fs.writeFileSync(OUT, text);
  const waiting = Object.values(runs).flatMap((r) => Object.values(r)).filter((r) => r.status === 'pending').length;
  console.log(`demo/data.js: ${CASES.length} conversations on ${Object.keys(models).length} models${waiting ? ` (${waiting} not recorded yet)` : ''}, ${Math.round(text.length / 1024)} KB`);
}

main().catch((e) => {
  console.error(e.message);
  process.exitCode = 2;
});
