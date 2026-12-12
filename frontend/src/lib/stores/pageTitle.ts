import { writable } from 'svelte/store';

/** What the open page shows, ahead of the orchestra's name in the browser tab; "" for the plain title. */
export const pageTitle = writable('');
