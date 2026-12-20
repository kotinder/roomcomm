// Run the shipped editor with a minimal offline DOM and a recording clipboard.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { editor, script, strings } = JSON.parse(require('node:fs').readFileSync(0,'utf8'));
new vm.Script(script);  // Exercise templating and quoting in the selected locale.
const origin = 'http://localhost:8778';
const url = origin + '/bc86b795-4c79-40ad-98e8-bd9941b9f4f3';
const copies = [];
const context = { URL, location: { origin }, navigator: { clipboard: {
  writeText(value) { copies.push(value); },
} } };
vm.runInNewContext(editor, context);
function field(mode) {
  return {
    value: '', dataset: {mode}, classList: {toggle() {}},
    addEventListener(event, callback) { this[event] = callback; },
    setAttribute(name, value) { this[name] = value; },
  };
}
async function check(created) {
  const tabs = ['read','talk','work'].map(field);
  const fields = {
    'input': created ? null : field(), 'textarea': field(),
    '[data-hint]': field(), '[role=status]': field(), '[data-copy]': field(),
    '[data-manage]': created ? field() : null,
  };
  const editor = context.inviteEditor({
    querySelectorAll: () => tabs, querySelector: name => fields[name],
  }, strings);
  const copy = fields['[data-copy]'].click;
  if (created) editor(url, 'Budget 15 000');
  else {
    await copy();
    assert(copies.pop().includes(strings.placeholder));
    for (const bad of [url + '?key=secret', 'https://other.invalid' + new URL(url).pathname]) {
      fields.input.value = bad;
      fields.input.input();
      await copy();
      assert.equal(copies.length, 0);
    }
    fields.input.value = url + '?lang=ru#msg-3';
    fields.input.input();
  }
  for (const tab of tabs) {
    if (tab.dataset.mode !== 'read') tab.click();
    assert.equal(tab['aria-pressed'], 'true');
    const draft = fields.textarea.value;
    assert(draft.includes(strings[tab.dataset.mode]));
    assert(draft.includes(url + '\n'));
    assert(draft.includes(origin + '/agents.md'));
    if (created) {
      assert.equal(fields['[data-manage]'].hidden, tab.dataset.mode !== 'work');
      assert.equal(fields['[data-manage]'].href, url + '#manage');
      assert.equal(draft.includes('Budget 15 000'), tab.dataset.mode !== 'read');
    }
    fields.textarea.value += '\nMy edit';
    fields.textarea.input();
    await copy();
    assert.equal(copies.pop(), draft + '\nMy edit');
  }
  fields.textarea.value += ' rk_fake_example_secret';
  await copy();
  assert.equal(copies.length, 0);
  tabs[0].click();
  assert(fields.textarea.value.includes('My edit'));
  if (created) {
    editor(url, '');
    assert.equal(tabs[0]['aria-pressed'], 'true');
    assert(!fields.textarea.value.includes('My edit'));
    editor(url, '', false);
    tabs[2].click();
    assert(fields['[data-manage]'].hidden);
    assert.equal(fields['[data-hint]'].textContent, strings.noOwner);
  }
}
(async () => { await check(true); await check(false); })().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
