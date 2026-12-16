// Render source-bound operands. The input contains data only.
package main

import (
	"encoding/json"
	"fmt"
	"os"
)

type operand struct {
	String *string
	Int    *int64
	Bytes  *[]byte
}

type request struct {
	Method string
	Format string
	Args   []operand
}

func main() {
	var requests []request
	if err := json.NewDecoder(os.Stdin).Decode(&requests); err != nil {
		panic(err)
	}
	results := make([][]byte, 0, len(requests))
	for _, r := range requests {
		args := make([]interface{}, len(r.Args))
		for i, a := range r.Args {
			switch {
			case a.String != nil:
				args[i] = *a.String
			case a.Int != nil:
				args[i] = *a.Int
			case a.Bytes != nil:
				args[i] = *a.Bytes
			default:
				panic("missing fmt operand")
			}
		}
		var row string
		switch r.Method {
		case "Print":
			row = fmt.Sprint(args...)
		case "Println":
			row = fmt.Sprintln(args...)
		case "Printf":
			row = fmt.Sprintf(r.Format, args...)
		default:
			panic("unknown fmt output method")
		}
		results = append(results, []byte(row))
	}
	if err := json.NewEncoder(os.Stdout).Encode(results); err != nil {
		panic(err)
	}
}
