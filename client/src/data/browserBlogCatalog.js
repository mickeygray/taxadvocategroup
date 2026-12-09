const catalog = window.tagBlogCatalogV1;

export const catalogAvailable = Array.isArray(catalog?.articles);
export const articles = catalogAvailable ? catalog.articles : [];
export const matchesPrerender = Boolean(catalog && catalog.revision ===
  document.getElementById("blog-catalog")?.dataset.revision);
