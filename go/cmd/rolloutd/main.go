package main

import (
	"fmt"
	rolloutdv1 "rolloutd/gen/rolloutd/v1"
)

func main() {
	span := &rolloutdv1.TokenSpan{
		TokenIds:      []int32{1, 2, 3},
		Logprobs:      []float32{-0.1, -0.2, -0.3},
		Trainable:     true,
		PolicyVersion: 0,
	}

	fmt.Printf(
		"rolloutd contract ready: token=%d trainable=%v policy_version=%s\n",
		len(span.TokenIds),
		span.Trainable,
		span.PolicyVersion,
	)
}
