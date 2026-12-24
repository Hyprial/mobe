// 已知限制：只看直接字段、字面量表及调用；不解析方法别名和跨函数数据流。
package main

import (
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/token"
	"go/types"
	"log"
	"os"
	"strconv"
	"strings"
)

var ports = map[string]string{
	"OrgRead": "<local-roster>", "RosterEvidence": "<local-roster>", "WithRosterPeer": "<local-roster>",
	"dmRoster": "dm-roster", "publishDMRoster": "dm-roster", "dispatchRoster": "dm-roster",
	"fetchAdmissionDescription": "org-admission-fetch", "serveAdmissionDescription": "org-admission-fetch",
	"exchange": "<exchange>", "exchangeVersion": "<exchange>", "dial": "<dial>",
	"dialControl": "<dial>", "DialTCPPort": "<dial>", "dialTCPPort": "<dial>",
	"SetAdmissionDescriptionProvider": "<callback>", "admissionDescription": "<callback>",
}
var known = map[string]string{
	"dmRosterOp": "dm-roster", "admissionFetchOp": "org-admission-fetch",
	"previewOp": "invite-preview-v1", "confirmOp": "invite-confirm-v1",
	"projectOp": "invite-project-v1", "invalidateOp": "invite-invalidate-v1",
}
var text = types.ExprString

func operation(e ast.Expr) string {
	if v, err := strconv.Unquote(text(e)); err == nil && v != "" {
		return v
	}
	if op := known[text(e)]; op != "" {
		return op
	}
	return "<dynamic>"
}
func field(e ast.Expr) bool {
	return e != nil && (text(e) == "op" || strings.HasSuffix(text(e), ".Op"))
}
func main() {
	var sources map[string]string
	if err := json.NewDecoder(os.Stdin).Decode(&sources); err != nil {
		log.Fatal(err)
	}
	out := map[string][][4]string{}
	for path, source := range sources {
		file, err := parser.ParseFile(token.NewFileSet(), path, source, parser.SkipObjectResolution)
		if err != nil {
			log.Fatal(err)
		}
		out[path] = [][4]string{}
		stack, branch := []string{"<package>"}, map[ast.Node]string{}
		ast.Inspect(file, func(n ast.Node) bool {
			if n == nil {
				stack = stack[:len(stack)-1]
				return true
			}
			scope := stack[len(stack)-1] + branch[n]
			add := func(op, purpose string, expr ast.Expr) {
				out[path] = append(out[path], [4]string{scope, op, purpose, text(expr)})
			}
			switch x := n.(type) {
			case *ast.FuncDecl:
				scope = x.Name.Name
				if x.Recv != nil {
					scope = text(x.Recv.List[0].Type) + "." + scope
				}
			case *ast.ForStmt, *ast.RangeStmt:
				scope += "/loop"
			case *ast.IfStmt:
				branch[x.Cond], branch[x.Body], branch[x.Else] = "/test", "/if:"+text(x.Cond), "/else:"+text(x.Cond)
			case *ast.AssignStmt:
				for i, lhs := range x.Lhs {
					if strings.HasSuffix(text(lhs), ".Op") && i < len(x.Rhs) {
						add(operation(x.Rhs[i]), "assign", lhs)
					}
				}
			case *ast.IndexExpr:
				if table, ok := x.X.(*ast.CompositeLit); field(x.Index) && ok {
					for _, entry := range table.Elts {
						if pair, ok := entry.(*ast.KeyValueExpr); ok {
							add(operation(pair.Key), "dispatch", pair.Key)
						} else {
							add("<dynamic>", "dispatch", x)
						}
					}
				} else if field(x.Index) {
					add("<dynamic>", "dispatch", x)
				}
			case *ast.SwitchStmt:
				if field(x.Tag) {
					for _, arm := range x.Body.List {
						for _, e := range arm.(*ast.CaseClause).List {
							add(operation(e), "switch", e)
						}
					}
				}
			case *ast.BinaryExpr:
				if (x.Op == token.EQL || x.Op == token.NEQ) && field(x.X) && !strings.HasSuffix(text(x.Y), ".Op") {
					add(operation(x.Y), "compare", x)
				}
			case *ast.KeyValueExpr:
				if key := text(x.Key); key == "Op" || key == `"op"` {
					add(operation(x.Value), "frame", x.Value)
				}
			case *ast.BasicLit:
				if v, err := strconv.Unquote(x.Value); err == nil && (strings.HasSuffix(v, "-read") || strings.HasSuffix(v, "-description")) {
					scope = strings.Split(scope, "/")[0]
					add(v, "event", x)
				}
			case *ast.SelectorExpr:
				if name := x.Sel.Name; name == "SealRoster" || name == "OpenRoster" {
					add("<local-roster>", name, x)
				}
			case *ast.CallExpr:
				parts := strings.Split(text(x.Fun), ".")
				name := parts[len(parts)-1]
				if op := ports[name]; op != "" {
					if op == "<exchange>" && len(x.Args) > 2 {
						if _, literal := x.Args[2].(*ast.CompositeLit); literal {
							break
						}
						op = operation(x.Args[2])
					}
					add(op, name, x)
				}
			}
			stack = append(stack, scope)
			return true
		})
	}
	if err := json.NewEncoder(os.Stdout).Encode(out); err != nil {
		log.Fatal(err)
	}
}
