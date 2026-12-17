import type { Recipe } from '../types'

export const sampleRecipe: Recipe = {
  id: 'sample-gajar-halwa',
  title: 'Gajar ka halwa',
  cookName: 'Nani',
  description: 'A winter favourite, made slowly and by feel.',
  duration: 'About 45 minutes',
  image: 'https://images.unsplash.com/photo-1605197580499-7e5f9c31c87e?auto=format&fit=crop&w=1400&q=85',
  language: 'Hindi',
  updatedAt: '2026-12-17T00:00:00.000Z',
  ingredients: [
    { name: 'Carrots', quantity: 'Grated, as shown' },
    { name: 'Milk', quantity: 'As needed; add when carrots look softened' },
    { name: 'Ghee', quantity: '“Thoda sa”', uncertain: true },
    { name: 'Sugar', quantity: 'To taste; Nani adds it by feel', uncertain: true },
    { name: 'Cardamom and chopped nuts', quantity: 'A little, if you like', uncertain: true },
  ],
  steps: [
    { id: 'grate', instruction: 'Grate the carrots and gather them in a wide, heavy pan.', timestamp: 8, spokenPhrase: '“Pehle gajar ko kaddukas kar lo.”', visualCue: 'The carrots are grated into fine, bright orange strands.' },
    { id: 'ghee', instruction: 'Warm a little ghee, then add the carrots and stir them gently.', timestamp: 42, spokenPhrase: '“Thoda sa ghee daalenge.”', visualCue: 'Carrots meet the warm ghee and begin to glisten.' },
    { id: 'milk', instruction: 'Keep stirring until the carrots soften and look glossy. Then pour in the milk.', timestamp: 126, spokenPhrase: '“Ab doodh daalenge.”', visualCue: 'Carrots look softened and glossy before milk is added.' },
    { id: 'reduce', instruction: 'Let it simmer, stirring now and then, until the milk has mostly reduced.', timestamp: 405, spokenPhrase: '“Dheere dheere pakne do.”', visualCue: 'The mixture becomes thicker and leaves a brief trail as the spoon moves.' },
    { id: 'finish', instruction: 'Taste, sweeten to your liking, and finish with cardamom and nuts.', timestamp: 690, spokenPhrase: '“Cheeni thoda dekh ke.”', visualCue: 'Nani tastes a spoonful, then sprinkles in the finishing touches.' },
  ],
  transcript: [
    { time: '00:08', text: 'Pehle gajar ko kaddukas kar lo.' },
    { time: '00:42', text: 'Thoda sa ghee daalenge… haan, bas.' },
    { time: '02:06', text: 'Ab doodh daalenge.' },
    { time: '06:45', text: 'Dheere dheere pakne do, beech beech mein chalate rehna.' },
    { time: '11:30', text: 'Cheeni thoda dekh ke. Zyada meetha humko nahi pasand.' },
  ],
}
