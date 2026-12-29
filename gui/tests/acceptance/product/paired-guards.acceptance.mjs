import test from 'node:test';
import { registerPairedGuards } from './paired-guard-checks.mjs';

registerPairedGuards(test);
