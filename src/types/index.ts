export type OutputLanguage = 'English' | 'Hindi' | 'Telugu'
export interface RecipeContext { dishName: string; cookName: string; language: OutputLanguage }
export interface VideoSelection { file: File; url: string; duration?: number }
