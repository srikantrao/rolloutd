// Package bird loads BIRD-SQL tasks, parses model actions and grades query results.
package bird

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

const System = `You have five turns. On each turn emit one tag only.
<sql> SELECT ...</sql> explores this SQLite databse. Inspect sqlite_master for schema
<answer>SELECT ...</answer> submits one final query on any turn.
Use read-only SELECT or WITH queries. Observations are truncated data.
Optional reasoning must be inside one leading <think>...</think> block`

var action = regexp.MustCompile(`(?s)^<(sql|answer)>(.*?)</(sql|answer)>$`)
var tag = regexp.MustCompile(`</?(sql|answer|python|think)>`)

type Task struct {
	ID         string
	DB         string
	File       string
	Question   string
	Hint       string
	Difficulty string
	Gold       string
	Expected   string
}

type Result struct {
	Status   string
	Digest   string
	Preview  string
	RunnerMS float64 `json:"runner_ms"`
}

func (t Task) Prompt() string {
	return fmt.Sprintf("Database: %s\nQuestion: %s\nHint: %s", t.DB, t.Question, t.Hint)
}

func Load(root string) ([]Task, error) {
	f, err := os.Open(filepath.Join(root, "private", "tasks.jsonl"))
	if err != nil {
		return nil, err
	}
	defer f.Close()
	decoder := json.NewDecoder(f)
	files := map[string]bool{}
	var tasks []Task
	for {
		var t Task
		// decoded and validate each task
		err := decoder.Decode(&t)
		if err == io.EOF {
			break
		}
		if err != nil {
			return nil, err
		}

		expected, decodeErr := hex.DecodeString(t.Expected)
		if decodeErr != nil || len(expected) != sha256.Size || filepath.Base(t.File) != t.File {
			return nil, fmt.Errorf("bad binding for %s", t.ID)
		}
		files[t.File] = true
		tasks = append(tasks, t)
	}
	if len(tasks) == 0 {
		return nil, errors.New("no eligible tasks")
	}
	dir := filepath.Join(root, "db")
	info, err := os.Lstat(dir)
	if err != nil || !info.IsDir() {
		return nil, errors.New("mount a physical directory")
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, err
	}
	for _, e := range entries {
		if !e.Type().IsRegular() || !files[e.Name()] {
			return nil, fmt.Errorf("unexpected mount entry %q", e.Name())
		}
		file, err := os.Open(filepath.Join(root, "db", e.Name()))
		if err != nil {
			return nil, err
		}
		h := sha256.New()
		_, err = io.Copy(h, file)
		file.Close()
		if err != nil {
			return nil, err
		}
		if hex.EncodeToString(h.Sum(nil))+".sqlite" != e.Name() {
			return nil, fmt.Errorf("database drift %s", e.Name())
		}
		delete(files, e.Name())
	}
	if len(files) != 0 {
		return nil, errors.New("missing database")
	}
	return tasks, nil
}

// Parse extracts the action kind ("sql" or "answer") and trimmed SQL from a
// model response, skipping an optional leading <think> block. It returns two
// empty strings for malformed actions or SQL outside the 1–32,768 byte range.
func Parse(text string) (kind, sql string) {
	text = strings.TrimSpace(text)
	// get rid of the thinking tokens
	if strings.HasPrefix(text, "<think>") {
		_, tail, ok := strings.Cut(text, "</think>")
		if !ok {
			return "", ""
		}
		text = strings.TrimSpace(tail)
	}
	// extract the sql which can be either final or preview
	match := action.FindStringSubmatch(text)
	if match == nil || match[1] != match[3] || tag.MatchString(match[2]) {
		return "", ""
	}
	sql = strings.TrimSpace(match[2])
	if sql == "" || len(sql) > 32768 {
		return "", ""
	}
	return match[1], sql
}

// Grade returns a reward and reason for a final query. A matching digest earns
// 1, while a mismatch, invalid query, timeout, or limit earns 0. An unexpected
// status or malformed digest on success returns an error.
func Grade(t Task, r Result) (float64, string, error) {
	switch r.Status {
	case "invalid", "timeout", "limit":
		return 0, r.Status, nil
	case "ok":
		digest, err := hex.DecodeString(r.Digest)
		if err != nil || len(digest) != sha256.Size {
			return 0, "", errors.New("missing or invalid result digest")
		}
		if r.Digest == t.Expected {
			return 1, "correct", nil
		}
		return 0, "mismatch", nil
	default:
		return 0, "", fmt.Errorf("unexpected runner status %q", r.Status)
	}
}
