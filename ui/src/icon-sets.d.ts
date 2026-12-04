declare module "virtual:icon-sets" {
  export function load(): Promise<{
    licences: { ph: string; ms: string };
    /** Phosphor regular: name, the SVG's inner markup (viewBox 0 0 256 256), its tags */
    ph: [string, string, string][];
    /** Material Symbols outlined 400: name, the one path's d (viewBox 0 -960 960 960) */
    ms: [string, string][];
  }>;
}
