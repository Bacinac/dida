/** The value, or a loud stop where the code cannot go on without it. `what` names
 *  the missing thing for whoever reads the error. */
export function need<T>(value: T | null | undefined, what: string): T {
  if (value === null || value === undefined) throw new Error(`${what} is missing`);
  return value;
}
