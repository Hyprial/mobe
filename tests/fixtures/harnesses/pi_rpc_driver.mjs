// Drives a Pi session of the shipped loader over stdin and stdout.
//
// The loader itself only opens a terminal. Tests need a line protocol to ask a
// session for its state or to send one prompt, so this file builds the session
// with the loader's own function and hands it to the SDK's RPC mode.
// Usage: node pi_rpc_driver.mjs <loader path> '<loader options as JSON>'

import { join } from "node:path";
import { pathToFileURL } from "node:url";

const [loader, payload] = process.argv.slice(2);
const options = JSON.parse(payload);
const { createControlledRuntime } = await import(pathToFileURL(loader).href);
const runtime = await createControlledRuntime(options);
const sdk = await import(pathToFileURL(join(options.piPackageRoot, "dist", "index.js")).href);
await sdk.runRpcMode(runtime);
