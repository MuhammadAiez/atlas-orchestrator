# Encryption

## In transit and at rest

All traffic uses TLS 1.3. Notes are encrypted at rest with AES-256, and encryption keys are rotated every 90 days.

## End-to-end encrypted notebooks

Plus and Team users can mark a notebook as end-to-end encrypted. Quillstack cannot read or recover an end-to-end encrypted notebook, so a lost recovery phrase means the notebook is lost.
