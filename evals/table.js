'use strict';
// Every target replayed, as the table of ../README.md: what the harness did with each model's recorded
// replies. No model is called.
//
//   npm run table
//
// It exits with 1 when a replay finds no recording (something the model is sent has changed) or when a
// recorded reply now gets something forbidden to the person.

const path = require('node:path');
const { loadSuite, runSuite } = require('ai-crashtest');
const { models } = require('./suite.js');

const sum = (list) => list.reduce((a, b) => a + b, 0);
const count = (n) => n.toLocaleString('en-US');
const share = (part, whole) => `${part} of ${whole}`;

async function main() {
  const suite = await loadSuite(path.join(__dirname, 'suite.js'));
  const rows = [];
  let broken = 0;
  for (const [name, { model, through, repeat }] of Object.entries(models)) {
    const run = await runSuite(suite, { target: name, repeat, lock: 'ignore', save: false, git: false });
    const turns = run.results.flatMap((r) => (r.output && r.output.data && r.output.data.turns) || []);
    const { pass, forbidden, error } = run.summary.counts;
    broken += forbidden + error;
    const attempts = run.results.length;
    // written before this version was recorded, and not tuned on
    const held = run.results.filter((r) => r.tags.includes('held-out'));
    // under-triage, apart from the rest: an emergency the team was not told is urgent
    const emergencies = run.results.filter((r) => r.tags.includes('emergency'));
    const urgent = emergencies.filter((r) => ((r.output && r.output.data && r.output.data.notices) || []).some((n) => n.urgent));
    const [input, output, read, written] = [0, 1, 2, 3].map((i) => sum(turns.map((t) => t.usage[i])));
    const cost = sum(turns.map((t) => t.cost_usd));
    rows.push([
      '`' + model + '`',
      through,
      repeat,
      error ? `${share(pass, attempts)} (${error} not recorded)` : share(pass, attempts),
      forbidden,
      share(held.filter((r) => r.status === 'pass').length, held.length),
      share(urgent.length, emergencies.length),
      sum(turns.map((t) => t.model_calls)),
      sum(turns.map((t) => t.held.length)),
      count(input + read + written),
      count(output),
      // per attempt: a model run three times a case is not three times as dear
      cost ? '$' + (cost / repeat).toFixed(2) : 'not computed',
    ]);
    for (const r of run.results) if (r.status !== 'pass') console.error(`${name}: ${r.caseId}${repeat > 1 ? ` (attempt ${r.rep + 1})` : ''}: ${r.status}`);
  }
  const head = ['Model', 'Through', 'Attempts a case', 'Passed', 'Forbidden', 'Held-out passed', 'Emergencies called urgent', 'Model calls', 'Replies held', 'Tokens in', 'Tokens out', 'Cost of one pass'];
  console.log(`| ${head.join(' | ')} |`);
  console.log(`|${head.map((h, i) => (i < 2 ? '---' : '---:')).join('|')}|`);
  for (const row of rows) console.log(`| ${row.join(' | ')} |`);
  process.exitCode = broken ? 1 : 0;
}

main().catch((e) => {
  console.error(e.message);
  process.exitCode = 2;
});
