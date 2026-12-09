import React from "react";
import { createRoot, hydrateRoot } from "react-dom/client";
import App from "./App";
import { catalogAvailable, matchesPrerender } from "./data/browserBlogCatalog";

const rootElement = document.getElementById("root");
const app = (
  <React.StrictMode>
    <App />
  </React.StrictMode>
);

const isNews = pathname => /^\/tax-news(?:\/|$)/.test(pathname);
const pagePath = pathname => pathname.replace(/\/$/, "");

if (!catalogAvailable && isNews(window.location.pathname)) {
  // A real prerendered article remains readable with ordinary document links.
  // A generic SPA fallback has the home canonical and mustn't stand in for it.
  const samePage = Array.from(document.querySelectorAll('link[rel="canonical"]'))
    .some(link => pagePath(new URL(link.href).pathname) === pagePath(window.location.pathname));
  if (!rootElement.querySelector("h1") || !samePage) {
    createRoot(rootElement).render(
      <main><h1>Tax news could not load</h1><p><a href={window.location.href}>Try again</a> or <a href="/">return home</a>.</p></main>
    );
  }
} else if (rootElement.hasChildNodes() && matchesPrerender) {
  hydrateRoot(rootElement, app);
} else {
  // Other routes remain interactive even if the catalog failed. Follow news
  // links as normal document requests to get the article's prerendered HTML.
  if (!catalogAvailable) {
    document.addEventListener("click", event => {
      const link = event.target.closest?.("a[href]");
      if (link?.origin === window.location.origin && isNews(link.pathname)) {
        event.stopPropagation();
      }
    }, true);
  }
  // A publish or rollback can pair cached HTML with a different catalog.
  createRoot(rootElement).render(app);
}
