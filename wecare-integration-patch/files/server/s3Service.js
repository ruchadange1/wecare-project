const { S3Client, PutObjectCommand, GetObjectCommand, DeleteObjectCommand } = require('@aws-sdk/client-s3');
const { getSignedUrl } = require('@aws-sdk/s3-request-presigner');

const s3 = new S3Client({
  region: process.env.AWS_REGION,
  credentials: {
    accessKeyId: process.env.AWS_ACCESS_KEY_ID,
    secretAccessKey: process.env.AWS_SECRET_ACCESS_KEY,
  },
});

/**
 * Creates a short-lived presigned URL the browser can PUT the file to directly.
 * The file bytes never pass through this server - only the metadata does.
 */
async function createPresignedUploadUrl({ key, contentType }) {
  const command = new PutObjectCommand({
    Bucket: process.env.S3_BUCKET_NAME,
    Key: key,
    ContentType: contentType,
  });
  return getSignedUrl(s3, command, { expiresIn: 300 }); // 5 minutes
}

async function deleteObject(key) {
  const command = new DeleteObjectCommand({
    Bucket: process.env.S3_BUCKET_NAME,
    Key: key,
  });
  await s3.send(command);
}

function publicUrlFor(key) {
  return `https://${process.env.S3_BUCKET_NAME}.s3.${process.env.AWS_REGION}.amazonaws.com/${key}`;
}

/**
 * Short-lived presigned GET URL so the AI service can download one TSR
 * without ever holding AWS credentials itself.
 */
async function createPresignedDownloadUrl(key) {
  const command = new GetObjectCommand({ Bucket: process.env.S3_BUCKET_NAME, Key: key });
  return getSignedUrl(s3, command, { expiresIn: 900 }); // 15 minutes
}

const local = require('./localStorage');

// In local mode no AWS call is ever made (and no AWS credentials are needed).
module.exports = local.isLocalMode()
  ? {
      createPresignedUploadUrl: async ({ key }) => local.createUploadUrl(key),
      createPresignedDownloadUrl: async () => null, // the AI service receives the file directly
      deleteObject: async (key) => local.deleteFile(key),
      publicUrlFor: local.publicUrlFor,
    }
  : { createPresignedUploadUrl, createPresignedDownloadUrl, deleteObject, publicUrlFor };
