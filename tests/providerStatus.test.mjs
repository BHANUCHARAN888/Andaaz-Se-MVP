import test from 'node:test'
import assert from 'node:assert/strict'
import { describeProcessingProviders } from '../src/services/providerStatus.ts'

test('describes AWS providers when all AI stages run on AWS', () => {
  const label = describeProcessingProviders({
    local_demo_mode: false,
    ai_providers: {
      transcription: 'aws_transcribe',
      visual_analysis: 'aws_bedrock',
      recipe_generation: 'aws_strands',
    },
  })
  assert.match(label, /AWS AI services/i)
  assert.doesNotMatch(label, /demo|local/i)
})

test('describes local AI providers when all AI stages run locally', () => {
  const label = describeProcessingProviders({
    local_demo_mode: true,
    ai_providers: {
      transcription: 'faster_whisper',
      visual_analysis: 'ollama',
      recipe_generation: 'local_llm',
    },
  })
  assert.match(label, /Local AI providers/i)
  assert.doesNotMatch(label, /AWS|demo/i)
})

test('clearly labels demo mode when all AI stages use demo providers', () => {
  const label = describeProcessingProviders({
    local_demo_mode: true,
    ai_providers: {
      transcription: 'demo',
      visual_analysis: 'demo',
      recipe_generation: 'demo',
    },
  })
  assert.match(label, /Demo mode/i)
  assert.match(label, /Simulated/i)
  assert.doesNotMatch(label, /AWS/i)
})

test('describes mixed local and AWS providers accurately', () => {
  const label = describeProcessingProviders({
    local_demo_mode: true,
    ai_providers: {
      transcription: 'faster_whisper',
      visual_analysis: 'aws_bedrock',
      recipe_generation: 'aws_strands',
    },
  })
  assert.match(label, /Mixed mode/i)
  assert.match(label, /Local and AWS/i)
})

test('describes mixed local AI and demo providers accurately', () => {
  const label = describeProcessingProviders({
    local_demo_mode: true,
    ai_providers: {
      transcription: 'faster_whisper',
      visual_analysis: 'ollama',
      recipe_generation: 'demo',
    },
  })
  assert.match(label, /Mixed mode/i)
  assert.match(label, /Local AI providers/i)
  assert.match(label, /demo/i)
  assert.doesNotMatch(label, /AWS/i)
})

test('uses a neutral non-claiming status before backend capabilities are loaded', () => {
  const label = describeProcessingProviders(undefined)
  assert.doesNotMatch(label, /AWS|local|demo/i)
})

test('labels Groq transcription as hosted', () => {
  const label = describeProcessingProviders({
    local_demo_mode: true,
    ai_providers: {
      transcription: 'groq_whisper',
      visual_analysis: 'frames_only',
      recipe_generation: 'grounded_local',
    },
  })
  assert.match(label, /Groq hosted transcription/i)
  assert.match(label, /local providers/i)
})

test('frames-only status explains the visual limitation', () => {
  const label = describeProcessingProviders({
    local_demo_mode: false,
    ai_providers: {
      transcription: 'faster_whisper',
      visual_analysis: 'frames_only',
      recipe_generation: 'grounded_local',
    },
  })
  assert.match(label, /frames only, no visual interpretation/i)
})
