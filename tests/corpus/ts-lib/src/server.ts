/**
 * A tiny server description.
 *
 * @module
 */

/** Options of {@link describe}. */
export interface ServerOptions {
  /** The port to listen on. */
  port: number;
}

/** Describe the address a server with these options listens on. */
export function describe(options: ServerOptions): string {
  return `http://localhost:${options.port}`;
}
