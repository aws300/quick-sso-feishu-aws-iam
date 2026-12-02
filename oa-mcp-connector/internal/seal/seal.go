// Package seal encrypts small secrets at rest (the upstream tokens) with
// AES-256-GCM and computes the HMAC used for CSRF tokens. The additional data
// binds a ciphertext to its record (e.g. the subject), so a sealed value
// copied to another user's record does not open.
package seal

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"errors"
	"fmt"
)

// Sealer holds the key.
type Sealer struct {
	aead cipher.AEAD
	mac  []byte
}

// New takes a 32-byte key.
func New(key []byte) (*Sealer, error) {
	if len(key) != 32 {
		return nil, errors.New("seal: key must be 32 bytes")
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, fmt.Errorf("seal: %w", err)
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		return nil, fmt.Errorf("seal: %w", err)
	}
	m := hmac.New(sha256.New, key)
	m.Write([]byte("csrf-key"))
	return &Sealer{aead: aead, mac: m.Sum(nil)}, nil
}

// Seal encrypts plaintext bound to aad.
func (s *Sealer) Seal(plaintext, aad []byte) []byte {
	nonce := make([]byte, s.aead.NonceSize())
	_, _ = rand.Read(nonce)
	return s.aead.Seal(nonce, nonce, plaintext, aad)
}

// Open decrypts what Seal produced with the same aad.
func (s *Sealer) Open(sealed, aad []byte) ([]byte, error) {
	n := s.aead.NonceSize()
	if len(sealed) < n {
		return nil, errors.New("seal: short ciphertext")
	}
	out, err := s.aead.Open(nil, sealed[:n], sealed[n:], aad)
	if err != nil {
		return nil, errors.New("seal: cannot open")
	}
	return out, nil
}

// Tag is a keyed MAC of v (URL-safe base64), for CSRF tokens.
func (s *Sealer) Tag(v string) string {
	m := hmac.New(sha256.New, s.mac)
	m.Write([]byte(v))
	return base64.RawURLEncoding.EncodeToString(m.Sum(nil))
}

// Check compares tag with Tag(v) in constant time.
func (s *Sealer) Check(v, tag string) bool {
	return hmac.Equal([]byte(s.Tag(v)), []byte(tag))
}
