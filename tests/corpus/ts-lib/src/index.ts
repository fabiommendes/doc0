/**
 * Arithmetic and geometry helpers.
 *
 * @packageDocumentation
 */

/** A point in the plane. */
export interface Point {
  x: number;
  y: number;
}

/**
 * Add two numbers.
 *
 * @param a - The first number.
 * @param b - The second number.
 * @returns The sum of `a` and `b`.
 */
export function add(a: number, b: number): number {
  return a + b;
}

/** The distance between two points. */
export function distance(a: Point, b: Point): number {
  return Math.hypot(a.x - b.x, a.y - b.y);
}
