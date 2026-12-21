const express = require('express');
const router = express.Router();
const db = require('../db');

const ANTHROPIC_API_KEY = process.env.ANTHROPIC_API_KEY || '';
// Check https://docs.claude.com/en/docs/about-claude/models for the current
// list of model names if this default ever stops working for your account.
const ANTHROPIC_MODEL = process.env.ANTHROPIC_MODEL || 'claude-sonnet-4-5-20250929';
const ANTHROPIC_API_URL = 'https://api.anthropic.com/v1/messages';

const SYSTEM_PROMPT = `You are the WeCare Support Agent Assistant, embedded in the internal
Support Agent dashboard. You help support agents understand customer service
uploads (device diagnostics, logs, photos, etc.) that customers submit
through the WeCare upload portal.

Rules:
- Only use the upload record data provided to you below. Never invent a
  serial number, ticket number, customer number, file name, or status that
  isn't present in the provided data.
- If the data needed to answer isn't in the provided records, say so plainly
  and suggest the agent search by a different serial/ticket/customer number.
- Be concise and factual - agents are using you mid-call with a customer.
- You may summarize, compare across records, or point out patterns (e.g.
  repeated uploads for the same device, files still pending a virus scan).`;

function buildContextBlock({ uploadId, deviceSerialNumber, ticketNumber, customerNumber }) {
  let rows;
  if (uploadId) {
    rows = db.prepare('SELECT * FROM service_uploads WHERE upload_id = ?').all(uploadId);
  } else if (deviceSerialNumber || ticketNumber || customerNumber) {
    const clauses = [];
    const params = {};
    if (deviceSerialNumber) { clauses.push('device_serial_number = @deviceSerialNumber'); params.deviceSerialNumber = deviceSerialNumber; }
    if (ticketNumber) { clauses.push('ticket_number = @ticketNumber'); params.ticketNumber = ticketNumber; }
    if (customerNumber) { clauses.push('customer_number = @customerNumber'); params.customerNumber = customerNumber; }
    rows = db.prepare(`SELECT * FROM service_uploads WHERE ${clauses.join(' OR ')} ORDER BY created_at DESC LIMIT 30`).all(params);
  } else {
    // No specific record picked - give the assistant the most recent uploads
    // across the board, so general questions ("anything pending scan?") work.
    rows = db.prepare('SELECT * FROM service_uploads ORDER BY created_at DESC LIMIT 30').all();
  }
  return rows;
}

router.post('/', async (req, res) => {
  try {
    if (!ANTHROPIC_API_KEY) {
      return res.status(500).json({ error: 'ANTHROPIC_API_KEY is not set in server/.env.' });
    }

    const { message, history, uploadId, deviceSerialNumber, ticketNumber, customerNumber } = req.body;
    if (!message || !message.trim()) {
      return res.status(400).json({ error: 'A message is required.' });
    }

    const records = buildContextBlock({ uploadId, deviceSerialNumber, ticketNumber, customerNumber });

    const contextText = records.length
      ? `Here are the relevant upload records (JSON):\n${JSON.stringify(records, null, 2)}`
      : 'No matching upload records were found for this context.';

    const messages = [
      ...(Array.isArray(history) ? history.slice(-10) : []).map(m => ({
        role: m.role === 'assistant' ? 'assistant' : 'user',
        content: m.content,
      })),
      { role: 'user', content: `${contextText}\n\nAgent question: ${message}` },
    ];

    const apiRes = await fetch(ANTHROPIC_API_URL, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'x-api-key': ANTHROPIC_API_KEY,
        'anthropic-version': '2023-06-01',
      },
      body: JSON.stringify({
        model: ANTHROPIC_MODEL,
        max_tokens: 1024,
        system: SYSTEM_PROMPT,
        messages,
      }),
    });

    const data = await apiRes.json();
    if (!apiRes.ok) {
      console.error('Anthropic API error:', data);
      return res.status(502).json({ error: data.error?.message || 'The AI assistant is unavailable right now.' });
    }

    const reply = (data.content || [])
      .filter(block => block.type === 'text')
      .map(block => block.text)
      .join('\n');

    res.json({ reply, recordsUsed: records.map(r => r.upload_id) });
  } catch (err) {
    console.error('chat error:', err);
    res.status(500).json({ error: 'Could not reach the AI assistant.' });
  }
});

module.exports = router;
