// TypeDoc plugin: names the module of the "." export.
//
// TypeDoc 0.28 strips the leading "./" of an entry point name
// (node-utils.js: name.replace(/^\.\/?/, "")), so the "." of the exports map
// becomes an empty name: a module without a label in the sidebar and the
// breadcrumb, and a page called modules/.html. The package name is used
// instead. It runs before the pages get their URLs.
import { Converter } from "typedoc";

export function load(app) {
  app.converter.on(Converter.EVENT_RESOLVE_END, (context) => {
    const project = context.project;
    const name = project.packageName || project.name;
    for (const child of project.children ?? []) {
      if (child.name === "") child.name = name;
    }
  });
}
