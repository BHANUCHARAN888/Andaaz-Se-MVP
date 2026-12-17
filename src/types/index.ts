export type OutputLanguage = 'English' | 'Hindi' | 'Telugu'
export interface RecipeContext { dishName: string; cookName: string; language: OutputLanguage }
export interface VideoSelection { file: File; url: string; duration?: number }
export interface RecipeStep { id: string; instruction: string; timestamp: number; spokenPhrase: string; visualCue: string }
export interface Recipe { id: string; title: string; cookName: string; description: string; image: string; duration: string; ingredients: { name: string; quantity?: string; uncertain?: boolean }[]; steps: RecipeStep[]; transcript: { time: string; text: string }[]; language: OutputLanguage; updatedAt: string }
