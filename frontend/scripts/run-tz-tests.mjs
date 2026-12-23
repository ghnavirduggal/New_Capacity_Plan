// Date tests in several time zones (review RE12-1): a date read as local midnight is only wrong
// east of UTC, and CI runs in UTC, so dates.test.mjs never caught the bug it was written for.
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const file = fileURLToPath(new URL("./dates.test.mjs", import.meta.url));
for (const tz of ["UTC", "Asia/Kolkata", "America/New_York", "Australia/Sydney"]) {
  const r = spawnSync(process.execPath, ["--experimental-strip-types", "--test", file], {
    stdio: "inherit", env: { ...process.env, TZ: tz },
  });
  if (r.status !== 0) {
    console.error(`dates.test.mjs failed in ${tz}`);
    process.exit(r.status ?? 1);
  }
}
