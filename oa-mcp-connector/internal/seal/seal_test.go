package seal

import (
	"bytes"
	"testing"
)

func TestSealOpen(t *testing.T) {
	s, err := New(bytes.Repeat([]byte{7}, 32))
	if err != nil {
		t.Fatal(err)
	}
	a, b := s.Seal([]byte("secret"), []byte("grant|u1")), s.Seal([]byte("secret"), []byte("grant|u1"))
	if bytes.Equal(a, b) || bytes.Contains(a, []byte("secret")) {
		t.Fatal("nonce reuse or plaintext visible")
	}
	if p, err := s.Open(a, []byte("grant|u1")); err != nil || string(p) != "secret" {
		t.Fatalf("open: %q %v", p, err)
	}
	// A record moved to another subject does not open.
	if _, err := s.Open(a, []byte("grant|u2")); err == nil {
		t.Fatal("wrong AAD accepted")
	}
	a[len(a)-1] ^= 1
	if _, err := s.Open(a, []byte("grant|u1")); err == nil {
		t.Fatal("tampered ciphertext accepted")
	}
	if _, err := s.Open([]byte{1, 2}, nil); err == nil {
		t.Fatal("short input accepted")
	}
	other, _ := New(bytes.Repeat([]byte{8}, 32))
	if _, err := other.Open(b, []byte("grant|u1")); err == nil {
		t.Fatal("other key accepted")
	}
}

func TestTag(t *testing.T) {
	s, _ := New(bytes.Repeat([]byte{7}, 32))
	tag := s.Tag("consent|abc")
	if !s.Check("consent|abc", tag) || s.Check("consent|abd", tag) || s.Check("consent|abc", "") {
		t.Fatal("tag check")
	}
	if _, err := New([]byte("short")); err == nil {
		t.Fatal("short key accepted")
	}
}
