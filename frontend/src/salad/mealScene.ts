/** Read-only projection. Only pass state accepted by the deterministic meal engine. */
export interface MealState {
  active_category: string | null
  categories: Record<string, { type: string; size: string | null; slots: Record<string, string[]> }>
}
// Les 7 modeles 3D de base (fichiers .glb dans public/models/salad/).
export type BaseModel = 'lettuce' | 'tomato' | 'cucumber' | 'chicken' | 'corn' | 'croutons' | 'caesar'
// Chaque ingredient visible : quel modele de base il reutilise, sa couleur et sa taille.
export const ingredientLooks: Record<string, { model: BaseModel; color?: string; size?: number; count?: number }> = {
  lettuce: { model: 'lettuce' },
  arugula: { model: 'lettuce', color: '#4f7f2a', size: .8 },
  spinach: { model: 'lettuce', color: '#2f5f24', size: .9 },
  red_cabbage: { model: 'lettuce', color: '#7b2f6e', size: .75 },
  tomato: { model: 'tomato' },
  cucumber: { model: 'cucumber' },
  chicken: { model: 'chicken' },
  corn: { model: 'corn' },
  carrot: { model: 'cucumber', color: '#e8741c', size: .8 },
  olives: { model: 'corn', color: '#2b2620', size: 1.35, count: 12 },
  red_onion: { model: 'cucumber', color: '#b45a8c', size: .85 },
  bell_pepper: { model: 'tomato', color: '#e3b21e', size: .85 },
  avocado: { model: 'croutons', color: '#9cbb4a', size: .95 },
  tuna: { model: 'chicken', color: '#e6c3ad', size: .85 },
  egg: { model: 'tomato', color: '#f3e6bd', size: .9 },
  mozzarella: { model: 'croutons', color: '#f7f3e6', size: 1.05 },
  croutons: { model: 'croutons' },
  grilled_corn: { model: 'corn', color: '#c98b23' },
  walnuts: { model: 'croutons', color: '#8a5a2b', size: .8, count: 9 },
  sesame_seeds: { model: 'corn', color: '#efe1b8', size: .45 },
  crispy_onions: { model: 'croutons', color: '#c98a3a', size: .7 },
  caesar: { model: 'caesar' },
  algerian: { model: 'caesar', color: '#d8742a' },
  honey_mustard: { model: 'caesar', color: '#d9a92b' },
  lemon_herbs: { model: 'caesar', color: '#cdd27a' },
  ranch: { model: 'caesar', color: '#f2efe4' },
}
// Identifiant du menu -> ingredient visible (ex. 'salad.ingredient.carrot' -> 'carrot').
export const ingredientAssets: Record<string, string> = {
  'salad.base.lettuce': 'lettuce',
  'salad.base.arugula': 'arugula',
  'salad.base.spinach': 'spinach',
  'salad.base.red_cabbage': 'red_cabbage',
  'salad.ingredient.tomato': 'tomato',
  'salad.ingredient.cucumber': 'cucumber',
  'salad.ingredient.grilled_chicken': 'chicken',
  'salad.ingredient.corn': 'corn',
  'salad.ingredient.carrot': 'carrot',
  'salad.ingredient.olives': 'olives',
  'salad.ingredient.red_onion': 'red_onion',
  'salad.ingredient.bell_pepper': 'bell_pepper',
  'salad.ingredient.avocado': 'avocado',
  'salad.ingredient.tuna': 'tuna',
  'salad.ingredient.egg': 'egg',
  'salad.ingredient.mozzarella': 'mozzarella',
  'salad.topping.croutons': 'croutons',
  'salad.topping.grilled_corn': 'grilled_corn',
  'salad.topping.walnuts': 'walnuts',
  'salad.topping.sesame_seeds': 'sesame_seeds',
  'salad.topping.crispy_onions': 'crispy_onions',
  'salad.sauce.caesar': 'caesar',
  'salad.sauce.algerian': 'algerian',
  'salad.sauce.honey_mustard': 'honey_mustard',
  'salad.sauce.lemon_herbs': 'lemon_herbs',
  'salad.sauce.ranch': 'ranch',
}
export type IngredientKind = string
// Vrai si l'ingredient forme un lit de feuilles (laitue, roquette, epinards, chou).
export const isLeafBase = (kind: string) => ingredientLooks[kind]?.model === 'lettuce'
export function projectMeal(state: MealState) {
  const salad = state.categories.salad
  const ids = salad ? Object.values(salad.slots).flat() : []
  return {
    visible: !!salad, scale: salad?.size === 'small' ? .82 : 1,
    ingredients: [...new Set(ids.filter(id => id in ingredientAssets).map(id => ingredientAssets[id]))],
    unmapped: ids.filter(id => !(id in ingredientAssets)),
  }
}
// Valid draft, deliberately incomplete: seven visual assets, not a confirmed meal.
export const demoMeal: MealState = {
  active_category: 'salad', categories: { salad: { type: 'salad', size: 'large', slots: {
    base: ['salad.base.lettuce'],
    ingredient: ['salad.ingredient.tomato','salad.ingredient.cucumber','salad.ingredient.grilled_chicken','salad.ingredient.corn'],
    topping: ['salad.topping.croutons'], sauce: ['salad.sauce.caesar'],
  } } },
}
