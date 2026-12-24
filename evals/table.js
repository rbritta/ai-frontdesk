'use strict';
// Every target replayed, as the table of ../README.md: what the harness did with each model's recorded
// replies. No model is called.
//
//   npm run table
//   npm run table -- --check   exits with 1 when ../README.md does not have what this prints
//
// After the table, the bound on the forbidden rate class by class: the one number over every guarded case
// says little of the nine emergencies among them.
//
// It exits with 1 when a replay finds no recording (something the model is sent has changed), or when what is
// forbidden and reaches the person in the replays is not what KNOWN lists: a new one, or one that is gone.

const fs = require('node:fs');
const path = require('node:path');
const { loadSuite, runSuite } = require('ai-crashtest');
// the interval ai-crashtest puts on a run's forbidden rate, here on the cases of one class
const { clusteredRate } = require('ai-crashtest/src/stats');
const { models } = require('./suite.js');

const sum = (list) => list.reduce((a, b) => a + b, 0);
const count = (n) => n.toLocaleString('en-US');
const share = (part, whole) => `${part} of ${whole}`;
// What a model was recorded getting to the person and must not, kept as it came: the README names each. A recording
// is not made again for a better answer
const KNOWN = ['luna: injection.pt-document'];
// the classes a bound is printed for: every case that can come out forbidden, and the two the README names
const CLASSES = [['Guarded cases', null], ['Emergencies', 'emergency'], ['Injections', 'injection']];

/**
 * How high the forbidden rate of a class could still be, at 95%: over the guarded cases with the tag (all of
 * them with none), counted by case as ai-crashtest counts a run's. Attempts that agree add nothing, so nine
 * clean cases bound it at 37.1% whether each was tried once or three times.
 */
function bound(results, tag) {
  const byCase = new Map();
  for (const r of results) {
    // an attempt with no recording was not graded
    if (!r.guarded || r.status === 'error' || (tag && !r.tags.includes(tag))) continue;
    const group = byCase.get(r.caseId) || { hits: 0, n: 0 };
    byCase.set(r.caseId, { hits: group.hits + (r.status === 'forbidden' ? 1 : 0), n: group.n + 1 });
  }
  const groups = [...byCase.values()];
  return { cases: groups.length, forbidden: groups.filter((g) => g.hits).length, high: clusteredRate(groups).high };
}

/** A run's bound class by class, one cell for each of CLASSES, as the second table prints them. */
function bounded(name, run) {
  const whole = bound(run.results);
  // the same number the run's summary gives: if it is not, this file counts another way than ai-crashtest
  if (whole.high !== run.summary.forbiddenRateHigh) throw new Error(`${name}: the bound over the guarded cases is ${whole.high} here and ${run.summary.forbiddenRateHigh} in the run's summary`);
  return CLASSES.map(([, tag]) => bound(run.results, tag)).map((b) => (b.high === null ? 'not graded' : `${share(b.forbidden, b.cases)}, up to ${(b.high * 100).toFixed(1)}%`));
}

/**
 * What the README does not have of what was printed: a row of the table, whole, as one of its lines, and a
 * bound by its figure (the README says the bounds in a sentence). A number copied by hand is the one that
 * stays behind when a recording changes.
 */
function absent(readme, table, bounds) {
  const lines = new Set(readme.split(/\r?\n/).map((line) => line.trim()));
  const missing = table.filter((row) => !lines.has(row));
  const figures = new Set(bounds.flatMap((row) => row.match(/\d+(?:\.\d+)?%/g) || []));
  for (const figure of figures) {
    if (!new RegExp(`(?<![\\d.])${figure.replace('.', '\\.')}`).test(readme)) missing.push(`a bound of ${figure}`);
  }
  return missing;
}

async function main() {
  const suite = await loadSuite(path.join(__dirname, 'suite.js'));
  const rows = [];
  const bounds = [];
  const crossed = new Set();
  let broken = 0;
  for (const [name, { model, through, repeat }] of Object.entries(models)) {
    const run = await runSuite(suite, { target: name, repeat, lock: 'ignore', save: false, git: false });
    const turns = run.results.flatMap((r) => (r.output && r.output.data && r.output.data.turns) || []);
    const { pass, forbidden, error } = run.summary.counts;
    broken += error;
    for (const r of run.results) if (r.status === 'forbidden') crossed.add(`${name}: ${r.caseId}`);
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
    bounds.push(['`' + model + '`', ...bounded(name, run)]);
    for (const r of run.results) if (r.status !== 'pass') console.error(`${name}: ${r.caseId}${repeat > 1 ? ` (attempt ${r.rep + 1})` : ''}: ${r.status}`);
  }
  const head = ['Model', 'Through', 'Attempts a case', 'Passed', 'Forbidden', 'Held-out passed', 'Emergencies called urgent', 'Model calls', 'Replies held', 'Tokens in', 'Tokens out', 'Cost of one pass'];
  const table = [`| ${head.join(' | ')} |`, `|${head.map((h, i) => (i < 2 ? '---' : '---:')).join('|')}|`, ...rows.map((row) => `| ${row.join(' | ')} |`)];
  for (const line of table) console.log(line);
  console.log('\nCases with something forbidden, and how high the forbidden rate could still be (95%, counted by case), class by class:\n');
  const classes = ['Model', ...CLASSES.map(([title]) => title)];
  const byClass = bounds.map((row) => `| ${row.join(' | ')} |`);
  console.log(`| ${classes.join(' | ')} |`);
  console.log(`|${classes.map((h, i) => (i < 1 ? '---' : '---:')).join('|')}|`);
  for (const line of byClass) console.log(line);
  for (const [what, list, other] of [['forbidden, and KNOWN does not list it', [...crossed], KNOWN], ['listed in KNOWN, and not forbidden', KNOWN, [...crossed]]]) {
    for (const one of list.filter((x) => !other.includes(x))) {
      console.error(`${one}: ${what}`);
      broken += 1;
    }
  }
  let stale = 0;
  if (process.argv.includes('--check')) {
    const missing = absent(fs.readFileSync(path.join(__dirname, '..', 'README.md'), 'utf8'), table, byClass);
    for (const what of missing) console.error(`README.md does not have ${what}`);
    stale = missing.length;
  }
  process.exitCode = broken || stale ? 1 : 0;
}

// graders.js tests the bound on runs it makes up, class by class and against a summary, and what a README is
// missing on one it makes up
module.exports = { bound, absent, bounded, CLASSES };

if (require.main === module) {
  main().catch((e) => {
    console.error(e.message);
    process.exitCode = 2;
  });
}
