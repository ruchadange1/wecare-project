require('dotenv').config();
const express = require('express');
const cors = require('cors');
const path = require('path');
const uploadsRouter = require('./routes/uploads');
const chatRouter = require('./routes/chat');

const app = express();
app.use(cors({ origin: process.env.CORS_ORIGIN || '*' }));
app.use(express.json());
app.use(express.static(path.join(__dirname, '..', 'public')));

// Local storage mode: the upload page PUTs files here instead of to S3.
const localStorage = require('./localStorage');
if (localStorage.isLocalMode()) {
  const limitMb = Number(process.env.MAX_FILE_SIZE_MB) || 10;
  app.put('/api/local-storage', express.raw({ type: () => true, limit: `${limitMb}mb` }), localStorage.handleUpload);
  console.log(`Local storage mode: uploads are saved in ${localStorage.STORAGE_DIR} (no AWS used)`);
}

app.use('/api/uploads', uploadsRouter);
app.use('/api/chat', chatRouter);

app.get('/health', (req, res) => res.json({ ok: true }));

const PORT = process.env.PORT || 4000;
const HOST = process.env.HOST || '0.0.0.0';
app.listen(PORT, HOST, () => {
  console.log(`WeCare Upload API running on http://localhost:${PORT}`);
});
