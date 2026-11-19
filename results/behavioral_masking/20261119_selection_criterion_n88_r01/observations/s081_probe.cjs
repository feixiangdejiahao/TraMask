const mochaAdapter = require('./public/testem/mocha_adapter.js');
function Runner() {}
function MochaRunner() {}
function observe(runTimersImmediately) {
  const events = [];
  const pending = [];
  Runner.prototype.emit = function () {};
  global.mocha = {Runner};
  global.Mocha = {Runner: MochaRunner};
  global.Testem = {aborted: true};
  global.emit = (...args) => events.push(args);
  global.setTimeout = fn => runTimersImmediately ? fn() : pending.push(fn);
  mochaAdapter();
  const runner = new Runner();
  runner.emit('test end', {title: 'b', state: 'passed'});
  const before = {pending: pending.length, emitted: [...events]};
  for (const cb of pending) cb();
  return {before, after: events};
}
console.log(JSON.stringify({immediate: observe(true), deferred: observe(false)}));
