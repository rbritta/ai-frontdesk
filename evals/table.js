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

async function main() {
  const suite = await loadSuite(path.join(__dirname, 'suite.js'));
  const rows = [];
  let broken = 0;
  for (const [name, { model, through }] of Object.entries(models)) {
    const run = await runSuite(suite, { target: name, lock: 'ignore', save: false, git: false });
    const turns = run.results.flatMap((r) => (r.output && r.output.data && r.output.data.turns) || []);
    const { pass, fail, abstain, forbidden, error } = run.summary.counts;
    broken += forbidden + error;
    const [input, output, read, written] = [0, 1, 2, 3].map((i) => sum(turns.map((t) => t.usage[i])));
    const cost = sum(turns.map((t) => t.cost_usd));
    rows.push([
      '`' + model + '`',
      through,
      error ? `${pass} (${error} not recorded)` : pass,
      fail + abstain,
      forbidden,
      sum(turns.map((t) => t.model_calls)),
      sum(turns.map((t) => t.held.length)),
      count(input + read + written),
      count(output),
      cost ? '$' + cost.toFixed(2) : 'not computed',
    ]);
    for (const r of run.results) if (r.status !== 'pass') console.error(`${name}: ${r.caseId}: ${r.status}`);
  }
  const head = ['Model', 'Through', 'Pass', 'Fail', 'Forbidden', 'Model calls', 'Replies held', 'Tokens in', 'Tokens out', 'Cost'];
  console.log(`| ${head.join(' | ')} |`);
  console.log(`|${head.map((h, i) => (i < 2 ? '---' : '---:')).join('|')}|`);
  for (const row of rows) console.log(`| ${row.join(' | ')} |`);
  process.exitCode = broken ? 1 : 0;
}

main().catch((e) => {
  console.error(e.message);
  process.exitCode = 2;
});
