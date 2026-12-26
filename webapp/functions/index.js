/**
 * The public example's only server part: its prompt box (wikiware/, the same files on every wikiware site; what is told about this one is
 * in wikiware.settings.js). Deployed with firebase.demo.json. The owner's app has no server: its files come from Firebase Storage.
 */
const { onRequest } = require("firebase-functions/v2/https");

require("firebase-admin").initializeApp();
const site = require("./wikiware/site");

exports.vtourwikiware = onRequest(site.options, site.handler);
