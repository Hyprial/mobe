// @vitest-environment node
import { onTestFinished, test } from 'vitest';
import { registerPairedGuards } from './paired-guard-checks.mjs';

registerPairedGuards((name, check) => test(name, () => check({ after: onTestFinished })));
