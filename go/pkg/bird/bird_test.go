package bird

import (
	"strings"
	"testing"
)

func TestProtocol(t *testing.T) {
	kind, sql := Parse("<think><sql>old</sql></think><answer>SELECT 2</answer>")
	if kind != "answer" || sql != "SELECT 2" {
		t.Fatal(kind, sql)
	}
	for _, s := range []string{"<answer> </answer>", "<python>x</python>",
		"<sql>x</sql><answer>y</answer>", "<sql>x</answer>"} {
		if k, _ := Parse(s); k != "" {
			t.Fatal(s)
		}
	}
	task := Task{Question: "amount?", Gold: "secret", Expected: strings.Repeat("a", 64)}
	if strings.Contains(task.Prompt(), task.Gold) {
		t.Fatal("leaked reference")
	}
	for _, tc := range []struct {
		r    Result
		want float64
	}{
		{Result{Status: "ok", Digest: task.Expected}, 1},
		{Result{Status: "ok", Digest: strings.Repeat("b", 64)}, 0},
		{Result{Status: "invalid"}, 0},
	} {
		got, _, err := Grade(task, tc.r)
		if err != nil || got != tc.want {
			t.Fatal(got, err)
		}
	}
	if _, _, err := Grade(task, Result{Status: "ok"}); err == nil {
		t.Fatal("missing digest")
	}
}
