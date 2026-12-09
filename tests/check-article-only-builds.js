// Run against two production builds that differ by exactly one new article.
// node tests/check-article-only-builds.js BEFORE_BUILD AFTER_BUILD NEW_SLUG
const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const [beforeDir, afterDir, slug] = process.argv.slice(2);
assert(beforeDir && afterDir && /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug),
  "Supply the original build, the next build and the added article slug");
const hash = bytes => createHash("sha256").update(bytes).digest("hex");

function inspect(directory) {
  const read = file => fs.readFileSync(path.join(directory, file));
  const { files } = JSON.parse(read("asset-manifest.json"));
  const main = files["main.js"].replace(/^\//, "");
  const catalog = read("data/blog-catalog-v1.js");
  const sandbox = { window: {} };
  vm.runInNewContext(catalog.toString("utf8"), sandbox, { timeout: 3000 });
  const { articles, revision } = sandbox.window.tagBlogCatalogV1;
  assert.equal(hash(JSON.stringify(articles)), revision);
  const catalogUrl = `/data/blog-catalog-v1.js?v=${revision}`;
  const html = read("tax-news/index.html").toString("utf8");
  const scripts = Array.from(html.matchAll(/<script\b[^>]*>/gi), match => match[0]);
  const catalogIndex = scripts.findIndex(tag => tag.includes(catalogUrl));
  const mainIndex = scripts.findIndex(tag => tag.includes(main));
  assert(catalogIndex >= 0 && mainIndex > catalogIndex,
    "The browser must run the matching catalog before the app");
  assert([scripts[catalogIndex], scripts[mainIndex]].every(tag =>
    /\sdefer(?:\s|=|>)/i.test(tag) && !/\sasync(?:\s|=|>)/i.test(tag)),
  "Catalog and app must run in order without blocking page parsing");
  return { main, hash: hash(read(main)), mapHash: hash(read(main + ".map")),
    articles, catalogUrl, read };
}

const before = inspect(beforeDir);
const after = inspect(afterDir);
assert.equal(before.main, after.main, "An article-only change renamed the app bundle");
assert.equal(before.hash, after.hash, "Application JavaScript changed");
assert.equal(before.mapHash, after.mapHash, "The application's source map changed");
assert.notEqual(before.catalogUrl, after.catalogUrl);
assert.deepEqual(Array.from(after.articles.slice(1), article => article.id),
  Array.from(before.articles, article => article.id));
assert.equal(after.articles[0].id, slug);
const articlePath = `/tax-news/${slug}`;
for (const name of ["index.html", "tax-news/index.html", `tax-news/${slug}/index.html`]) {
  const html = after.read(name).toString("utf8");
  assert(html.includes(after.catalogUrl), `Mismatched catalog on ${name}`);
  assert(html.includes(articlePath), `Missing article link or canonical on ${name}`);
}
assert(after.read("sitemap.xml").toString("utf8").includes(articlePath));
console.log("Article-only builds verified, including byte-identical main JavaScript and map.");
