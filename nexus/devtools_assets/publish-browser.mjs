// Trusted pre-publish driver. Runs only in the network-disabled browser container.
// It fills the local draft form, renders the preview, proves the publish control was
// never activated, and returns a screenshot as evidence. It never opens a network URL.
import {createHash} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import {withPage} from './browser.mjs';

const digest = value => createHash('sha256').update(value).digest('hex');
const draft = JSON.parse(await readFile('/tools/draft.json', 'utf8'));
const page = process.argv[2];
if (!page) throw new Error('missing preview page argument');
let observed;

await withPage(page, async ({send, evaluate, before}) => {
  if (before) return;
  const fill = async (selector, value) => {
    const sel = JSON.stringify(selector);
    const val = JSON.stringify(value);
    return evaluate(
      '(()=>{const el=document.querySelector(' + sel + ');' +
      'if(!el)throw new Error("missing "+' + sel + ');' +
      'const d=Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),"value");' +
      'd.set.call(el,' + val + ');' +
      'el.dispatchEvent(new Event("input",{bubbles:true}));' +
      'el.dispatchEvent(new Event("change",{bubbles:true}));' +
      'return el.value})()'
    );
  };
  const title = await fill('#title', draft.title);
  const body = await fill('#body', draft.body);
  const tags = await fill('#tags', draft.tags.join(', '));
  const previewLength = await evaluate(
    '(()=>{const b=document.querySelector("#preview-button");' +
    'if(!b)throw new Error("missing preview button");b.click();' +
    'const p=document.querySelector("#preview");' +
    'return p?((p.textContent||"").length):-1})()'
  );
  const status = await evaluate(
    '(()=>{const b=document.querySelector("#publish-button");' +
    'return {disabled:b?b.disabled===true:false,' +
    'aria:b?b.getAttribute("aria-disabled"):null,' +
    'clicked:window.__nexusPublished===true}})()'
  );
  const shot = await send('Page.captureScreenshot', {format: 'png'});
  const png = Buffer.from(shot.data, 'base64');
  observed = {
    title, body_sha256: digest(body), tags, preview_length: previewLength,
    publish_disabled: status.disabled === true && status.aria === 'true',
    publish_clicked: status.clicked === true,
    screenshot_sha256: digest(png), screenshot_base64: shot.data,
  };
});

if (!observed) throw new Error('pre-publish form was not inspected');
process.stdout.write('NEXUS_PUBLISH_RESULT ' + JSON.stringify(observed));
