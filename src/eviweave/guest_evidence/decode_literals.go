// Decode source literals using the host Go language syntax.
package main

import (
	"encoding/json"
	"os"
	"strconv"
	"unicode/utf8"
)

type decoded struct {
	Text   string `json:"text"`
	Reason string `json:"reason"`
}

func main() {
	var literals []string
	if err := json.NewDecoder(os.Stdin).Decode(&literals); err != nil {
		panic(err)
	}
	values := make([]decoded, len(literals))
	for i, literal := range literals {
		value, err := strconv.Unquote(literal)
		switch {
		case err != nil:
			values[i].Reason = "invalid_go_string_literal"
		case !utf8.ValidString(value):
			values[i].Reason = "guest_input_not_utf8"
		default:
			values[i].Text = value
		}
	}
	if err := json.NewEncoder(os.Stdout).Encode(values); err != nil {
		panic(err)
	}
}
