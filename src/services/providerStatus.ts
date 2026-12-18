import type { Capabilities } from './api.ts'

export type ProviderCapabilities = Pick<Capabilities, 'local_demo_mode' | 'ai_providers'>

const FALLBACK_STATUS = 'Backend status · Processing mode reported by the Andaaz Se server'

function classifyProvider(provider: string): 'aws' | 'local' | 'demo' | null {
  const normalized = provider.trim().toLowerCase()
  if (!normalized) return null
  if (normalized.startsWith('aws_')) return 'aws'
  if (normalized === 'demo') return 'demo'
  return 'local'
}

export function describeProcessingProviders(capabilities?: ProviderCapabilities | null): string {
  const providers = capabilities?.ai_providers
  if (!providers) {
    if (capabilities?.local_demo_mode === true) {
      return 'Backend status · Demo mode · Simulated providers are active'
    }
    return FALLBACK_STATUS
  }

  let hasAws = false
  let hasLocal = false
  let hasDemo = false

  for (const provider of [
    providers.transcription,
    providers.visual_analysis,
    providers.recipe_generation,
  ]) {
    const kind = classifyProvider(provider)
    if (kind === 'aws') hasAws = true
    else if (kind === 'local') hasLocal = true
    else if (kind === 'demo') hasDemo = true
  }

  if (hasAws && hasLocal && hasDemo) {
    return 'Backend status · Mixed mode · Local and AWS AI services are active with simulated demo stages'
  }
  if (hasAws && hasLocal) {
    return 'Backend status · Mixed mode · Local and AWS AI services are both active'
  }
  if (hasLocal && hasDemo) {
    return 'Backend status · Mixed mode · Local AI providers and simulated demo stages are active'
  }
  if (hasAws && hasDemo) {
    return 'Backend status · Mixed mode · AWS AI services and simulated demo stages are active'
  }
  if (hasAws) {
    return 'Backend status · AWS AI services are processing this video'
  }
  if (hasLocal) {
    return 'Backend status · Local AI providers are processing this video'
  }
  if (hasDemo) {
    return 'Backend status · Demo mode · Simulated AI providers are running'
  }
  return FALLBACK_STATUS
}
