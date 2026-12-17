// Trusted reporter lives outside the generated project and runs in the parent
// test runner. Child stdout/stderr is never interpreted as test evidence.
export default async function* reporter(source) {
  let tests = 0;
  let failed = 0;
  const coverage = {};
  for await (const {type, data} of source) {
    if (type === 'test:coverage') {
      for (const file of data.summary.files) {
        if (file.path.startsWith('/project/')) {
          // V8's function list excludes the module wrapper. Ignored lines
          // cannot create a call: count actual invocations, not percentages.
          coverage[file.path.slice('/project/'.length)] = file.functions.filter(fn => fn.count > 0).length;
        }
      }
    }
    if (type === 'test:fail') {
      failed++;
      if (failed <= 5) {
        const error = data.details?.error;
        yield 'NEXUS_TEST_FAILURE ' + JSON.stringify({
          name: String(data.name).slice(0, 80),
          message: String(error?.cause?.message || error?.message || 'test failed').slice(0, 200),
          line: data.line
        }) + '\n';
      }
    }
    // Node 26 reports empty files as a line-1 file-level pass. Its name is the
    // absolute file path; count only named test cases, never that wrapper.
    if (type === 'test:pass' && data.line > 0 && data.name !== data.file && data.details?.type !== 'suite'
        && !data.skip && !data.todo) tests++;
  }
  yield 'NEXUS_TEST_RESULT ' + JSON.stringify({tests, failed, coverage}) + '\n';
}
