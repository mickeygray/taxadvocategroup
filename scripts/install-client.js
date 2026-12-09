const { execFileSync, execSync } = require("node:child_process");
const { realpathSync } = require("node:fs");
const path = require("node:path");

const root = path.join(__dirname, "..");
const origin = "/var/www/taxadvocategroup";
if (process.platform === "linux" && realpathSync(root) === origin) {
  execFileSync("python3", ["-IB", path.join(__dirname, "origin-client-build.py")], {
    cwd: origin,
    stdio: "inherit",
  });
} else {
  execSync("npm install --prefix client && npm run build --prefix client", {
    cwd: root,
    stdio: "inherit",
  });
}
