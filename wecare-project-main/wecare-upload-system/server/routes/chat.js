/**
 * Chat route — DISABLED.
 *
 * This route previously called the Anthropic API directly (Claude).
 * Per the project requirement that Ollama is the only LLM provider,
 * and that no external LLM API calls are made from production code,
 * this route now returns 503 Service Unavailable.
 *
 * To re-enable an internal chat assistant, route requests through
 * the Python AI service (which uses Ollama exclusively) rather than
 * calling an external hosted API here.
 *
 * The dashboard chat panel UI is unaffected; it will display
 * "The AI assistant is unavailable right now." when it hits this endpoint.
 */
const express = require('express');
const router = express.Router();

router.post('/', (req, res) => {
  res.status(503).json({
    error:
      'The chat assistant has been disabled. ' +
      'All AI generation now runs through the AI service (Ollama). ' +
      'Contact your system administrator.',
  });
});

module.exports = router;
