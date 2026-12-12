// Adds rename-root.mjs to the plugins of TypeDoc without replacing the ones
// the project configures.
//
// The --plugin option of the command line replaces the "plugin" list of
// typedoc.json, so doc0 cannot use it. Instead, post_build starts TypeDoc with
// NODE_OPTIONS=--import=<this file>, and this file wraps
// Application.bootstrapWithPlugins to add one more options reader. That
// reader runs after the others (higher order) and appends the plugin to the
// list they produced.
import { fileURLToPath } from "node:url";
import { Application } from "typedoc";

const plugin = fileURLToPath(new URL("./rename-root.mjs", import.meta.url));
const reader = {
  name: "doc0",
  order: 400,
  supportsPackages: false,
  read(container) {
    container.setValue("plugin", [...container.getValue("plugin"), plugin]);
  },
};

const bootstrap = Application.bootstrapWithPlugins;
Application.bootstrapWithPlugins = function (options, readers) {
  return bootstrap.call(this, options, readers && [...readers, reader]);
};
