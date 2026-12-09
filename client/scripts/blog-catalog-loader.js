const { createHash } = require("node:crypto");

// Used only by the HTML template's child compilation. The browser bundle never
// imports the catalog, and the publisher still updates its original source.
module.exports = function emitBlogCatalog() {
  const filename = require.resolve(this.resourcePath);
  delete require.cache[filename];
  const articles = JSON.stringify(require(filename));
  const revision = createHash("sha256").update(articles).digest("hex");
  const scriptData = articles.replace(/\u2028/g, "\\u2028").replace(/\u2029/g, "\\u2029");
  const asset = `window.tagBlogCatalogV1={revision:"${revision}",articles:${scriptData}};\n`;
  this.emitFile("data/blog-catalog-v1.js", asset);
  return `module.exports = "${revision}";`;
};
