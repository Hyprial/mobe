import { fixture } from './support/fixture-3179.mjs';
import { run } from './support/runtime.mjs';
import { reset } from './reset.mjs';

await run({ 'F15.05': evidence => fixture('main', data => reset(evidence, data, true)) });
