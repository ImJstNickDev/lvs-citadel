package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestScaleOption(t *testing.T) {
	t.Setenv("LVS_INSTALLER_SCALE", "")
	for _, tc := range []struct {
		args []string
		env  string
		want float64
		bad  bool
	}{
		{nil, "", 1, false},
		{[]string{"--scale", "1.5"}, "", 1.5, false},
		{[]string{"--scale", "0.5"}, "", 0.5, false},
		{[]string{"--scale", "3"}, "", 3, false},
		{nil, "2", 2, false},
		{nil, "1,25", 1.25, false},                    // Italian decimal comma
		{[]string{"--scale", "1.5"}, "2", 1.5, false}, // the option wins
		{[]string{"--scale", "4"}, "", 4, false},      // beyond what is tested, still allowed
		{[]string{"--scale", "9"}, "", 0, true},
		{[]string{"--scale", "-1"}, "", 0, true},
		{nil, "big", 0, true},
	} {
		t.Setenv("LVS_INSTALLER_SCALE", tc.env)
		c, err := parse("gui", tc.args)
		if tc.bad {
			if err == nil {
				t.Errorf("%v %q: no error", tc.args, tc.env)
			}
			continue
		}
		if err != nil || c.scale != tc.want {
			t.Errorf("%v %q: scale %v, err %v; want %v", tc.args, tc.env, c, err, tc.want)
		}
	}
}

func TestActivationWait(t *testing.T) {
	var got string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got = r.URL.RawQuery
		if r.Header.Get("Authorization") != "Bearer tok" {
			w.WriteHeader(401)
			return
		}
		w.Write([]byte(`{"license":"0007","activated":true,"activated_at":1700000000,` +
			`"device":{"model":"TB-8505F","serial":"HA1X"},"code":null}`))
	}))
	defer srv.Close()
	s := &session{URL: srv.URL, Token: "tok"}
	a, err := s.activationWait(context.Background(), "7", false, 25, 123)
	if err != nil {
		t.Fatal(err)
	}
	if got != "wait=25&since=123" {
		t.Errorf("query %q", got)
	}
	if !a.Activated || a.ActivatedAt != 1700000000 || a.Device["serial"] != "HA1X" || a.Code != "" {
		t.Errorf("activation %+v", a)
	}
	if _, err := s.activation("7", false); err != nil || got != "" {
		t.Errorf("plain GET: query %q err %v", got, err)
	}
	// a cancelled watch ends the request at once
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	start := time.Now()
	if _, err := s.activationWait(ctx, "7", false, 25, 0); err == nil || time.Since(start) > time.Second {
		t.Errorf("cancelled: err %v after %v", err, time.Since(start))
	}
}
