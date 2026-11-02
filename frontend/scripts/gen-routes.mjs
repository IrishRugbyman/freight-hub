// Regenerates src/routeTree.gen.ts (gitignored) before `tsc -b`, which would otherwise
// type-check against a stale tree on any new route. Same options as the Vite plugin.
import { Generator, getConfig } from '@tanstack/router-generator'

const root = process.cwd()
const config = getConfig(
  { target: 'react', routesDirectory: './src/routes', autoCodeSplitting: true },
  root,
)
await new Generator({ config, root }).run()
