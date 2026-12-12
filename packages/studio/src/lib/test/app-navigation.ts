// Components under test only register navigation callbacks; nothing navigates in a component test.
export function afterNavigate() {}
export function beforeNavigate() {}
export function onNavigate() {}
export async function goto() {}
