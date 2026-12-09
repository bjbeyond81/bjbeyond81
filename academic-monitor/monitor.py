"""Public academic API monitor. No paid services. Errors are not zero citations."""
import json, os, urllib.request, urllib.parse, urllib.error, datetime, time, re
from pathlib import Path
DOIS = ["10.5281/zenodo.24209866","10.5281/zenodo.24221577","10.5281/zenodo.24284935","10.5281/zenodo.24221578","10.5281/zenodo.24686385","10.5281/zenodo.24694350","10.17605/osf.io/yec62"]
def get(url):
    req=urllib.request.Request(url,headers={"User-Agent":"BJAcademicMonitor/1.0","Accept":"application/json"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req,timeout=15) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 502, 503, 504) or attempt:
                raise
            try:
                delay=int(e.headers.get("Retry-After","5"))
            except ValueError:
                delay=5
            if delay>20:
                raise
            time.sleep(max(1,delay))
def norm(value):
    return re.sub(r"[^a-z0-9]+"," ",str(value).lower()).strip()
def doi_norm(value):
    return str(value or "").lower().removeprefix("https://doi.org/").removeprefix("http://doi.org/")
def crossref_fallback(doi,title):
    q={"query.bibliographic":title or doi,"rows":20}
    items=get("https://api.crossref.org/works?"+urllib.parse.urlencode(q))["message"]["items"]
    exact=[]; citing=[]
    for item in items:
        key=doi_norm(item.get("DOI"))
        if key==doi_norm(doi):
            exact.append(item)
        if any(doi_norm(ref.get("DOI"))==doi_norm(doi) for ref in item.get("reference",[])):
            citing.append({"doi":key,"title":item.get("title"),"authors":item.get("author",[])})
    return {"status":"fallback_partial","citation_count":exact[0].get("is-referenced-by-count") if exact else None,"citing_works":citing,"search_candidates":len(items),"note":"Ranked title search is not exhaustive; only exact DOI reference matches count."}
def openaire_relations(record):
    response=record.get("response",{})
    total=response.get("header",{}).get("total",{})
    if isinstance(total,dict): total=total.get("$")
    relations=[]
    def visit(node):
        if isinstance(node,dict):
            for k,v in node.items():
                if k.split(":")[-1].lower() in ("rel","relation","relationships"):
                    relations.extend(v if isinstance(v,list) else [v])
                else: visit(v)
        elif isinstance(node,list):
            for v in node: visit(v)
    visit(response.get("results"))
    return {"matched_records":total,"relations":relations,"note":"Relations are unclassified; not necessarily incoming citations."}
def citation_groups(rows):
    groups={}
    for r in rows:
        for item in r.get("incoming_citations",[])+r.get("citing_works",[]):
            key=doi_norm(item.get("doi") or (item.get("externalIds") or {}).get("DOI"))
            if not key and r["source"]=="Semantic Scholar" and item.get("paperId"):
                key="s2:"+item["paperId"]
            if not key: continue
            family=doi_norm(item.get("concept_doi")) or key
            g=groups.setdefault(family,{"family":family,"dois":[],"targets":[],"sources":[],"metadata":[]})
            for field,value in (("dois",key),("targets",r["doi"]),("sources",r["source"])):
                if value not in g[field]: g[field].append(value)
            if item not in g["metadata"]: g["metadata"].append(item)
    return list(groups.values())
def semantic_batch():
    params=urllib.parse.urlencode({"fields":"paperId,title,externalIds,authors,citationCount"})
    headers={"User-Agent":"BJAcademicMonitor/1.1","Accept":"application/json","Content-Type":"application/json"}
    if os.getenv("SEMANTIC_SCHOLAR_API_KEY"):
        headers["x-api-key"]=os.environ["SEMANTIC_SCHOLAR_API_KEY"]
    body=json.dumps({"ids":["DOI:"+doi for doi in DOIS]}).encode()
    req=urllib.request.Request("https://api.semanticscholar.org/graph/v1/paper/batch?"+params,data=body,headers=headers,method="POST")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req,timeout=25) as response:
                data=json.load(response)
            if not isinstance(data,list) or len(data)!=len(DOIS):
                raise ValueError("Unexpected batch response")
            return dict(zip(DOIS,data)),None
        except urllib.error.HTTPError as e:
            if e.code not in (429,502,503,504) or attempt==2:
                return {},{"error":type(e).__name__,"http_status":e.code,"response_detail":e.read(1024).decode("utf-8","replace") if not os.getenv("SEMANTIC_SCHOLAR_API_KEY") else "redacted"}
            try: delay=int(e.headers.get("Retry-After",str(10*2**attempt)))
            except ValueError: delay=10*2**attempt
            if delay>60: return {},{"error":"Retry-After exceeds budget","http_status":e.code}
            time.sleep(max(1,delay))
        except Exception as e:
            return {},{"error":type(e).__name__}
def semantic_citations(paper):
    if paper.get("citationCount")==0:
        return [],"complete"
    if not paper.get("paperId"):
        return [],"unknown_missing_paper_id"
    if paper.get("citationCount") is None:
        return [],"unknown_missing_count"
    headers={"User-Agent":"BJAcademicMonitor/1.2","Accept":"application/json"}
    if os.getenv("SEMANTIC_SCHOLAR_API_KEY"):
        headers["x-api-key"]=os.environ["SEMANTIC_SCHOLAR_API_KEY"]
    items=[]; offset=0
    for _ in range(5):
        time.sleep(2)
        q=urllib.parse.urlencode({"fields":"title,externalIds,authors,url","limit":100,"offset":offset})
        url="https://api.semanticscholar.org/graph/v1/paper/"+urllib.parse.quote(paper["paperId"],safe="")+"/citations?"+q
        try:
            with urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=15) as response:
                page=json.load(response)
            if not isinstance(page.get("data"),list):
                return items,"invalid_response"
            items.extend(x["citingPaper"] for x in page["data"] if isinstance(x.get("citingPaper"),dict))
            if page.get("next") is None:
                return items,"complete" if len(items)>=paper["citationCount"] else "partial_count_mismatch"
            offset=int(page["next"])
        except urllib.error.HTTPError as e:
            return items,"http_"+str(e.code)
        except Exception as e:
            return items,type(e).__name__
    return items,"partial_page_limit"
def run():
    rows=[]
    titles={}
    batch,batch_error=semantic_batch()
    for doi in DOIS:
        d=urllib.parse.quote(doi,safe="")
        oa="https://api.openalex.org/works/https://doi.org/"+doi
        if os.getenv("OPENALEX_API_KEY"):
            oa+="?"+urllib.parse.urlencode({"api_key":os.environ["OPENALEX_API_KEY"]})
        urls={"OpenAlex":oa,"DataCite":"https://api.datacite.org/dois/"+d,"Crossref":"https://api.crossref.org/works/"+d,"Semantic Scholar":"https://api.semanticscholar.org/graph/v1/paper/DOI:"+d+"?fields=title,citationCount,citations.title,citations.externalIds","OpenAIRE":"https://api.openaire.eu/search/publications?"+urllib.parse.urlencode({"doi":doi,"format":"json"})}
        if doi.startswith("10.5281/zenodo."):
            urls["Zenodo"]="https://zenodo.org/api/records/"+doi.split(".")[-1]
        for source,url in urls.items():
            row={"doi":doi,"source":source,"status":"ok","citation_count":None}
            try:
                if source=="Semantic Scholar":
                    if batch_error:
                        row.update(status="unavailable",**batch_error)
                        rows.append(row)
                        continue
                    j=batch.get(doi)
                    if j is None:
                        row.update(status="not_indexed",note="DOI not returned by Semantic Scholar; count unknown.")
                        rows.append(row)
                        continue
                else:
                    j=get(url)
                if source=="OpenAlex":
                    row.update(title=j.get("display_name"),citation_count=j.get("cited_by_count"),record_id=j.get("id"))
                    titles[doi]=j.get("display_name")
                    if row["citation_count"]:
                        q={"filter":"cites:"+j["id"].rsplit("/",1)[-1],"per-page":50}
                        if os.getenv("OPENALEX_API_KEY"): q["api_key"]=os.environ["OPENALEX_API_KEY"]
                        try:
                            row["citing_works"]=[{"title":w.get("display_name"),"doi":w.get("doi"),"id":w.get("id"),"authors":[a.get("author",{}).get("display_name") for a in w.get("authorships",[])]} for w in get("https://api.openalex.org/works?"+urllib.parse.urlencode(q)).get("results",[])]
                        except Exception as e: row["citing_works_status"]=type(e).__name__
                elif source=="Crossref":
                    m=j["message"];row.update(title=m.get("title"),citation_count=m.get("is-referenced-by-count"))
                elif source=="DataCite":
                    a=j["data"]["attributes"];row.update(title=a.get("titles"),citation_count=a.get("citationCount"),related_identifiers=a.get("relatedIdentifiers",[]))
                    row["incoming_citations"]=[]
                    links=j["data"].get("relationships",{}).get("citations",{}).get("data")
                    if links is None:
                        row["incoming_status"]="not returned"
                    else:
                        for link in links:
                            identifier=link.get("id","")
                            item={"doi":identifier}
                            try:
                                meta=get("https://api.datacite.org/dois/"+urllib.parse.quote(identifier,safe=""))["data"]["attributes"]
                                item.update(titles=meta.get("titles"),creators=meta.get("creators"),publisher=meta.get("publisher"))
                                versions=[doi_norm(v.get("relatedIdentifier")) for v in meta.get("relatedIdentifiers",[]) if v.get("relationType")=="IsVersionOf" and v.get("relatedIdentifierType")=="DOI"]
                                if len(set(versions))==1: item["concept_doi"]=versions[0]
                            except Exception as e: item["metadata_error"]=type(e).__name__
                            row["incoming_citations"].append(item)
                        row["incoming_status"]="returned"
                    row["incoming_ids_count"]=len(row["incoming_citations"])
                elif source=="Semantic Scholar":
                    row.update(title=j.get("title"),citation_count=j.get("citationCount"),record_id=j.get("paperId"))
                    row["citing_works"],row["citing_works_status"]=semantic_citations(j)
                elif source=="Zenodo":
                    row.update(title=j.get("metadata",{}).get("title"),stats=j.get("stats"))
                else:
                    row["record"]=j
                    row.update(openaire_relations(j))
            except Exception as e:
                row.update(status="unavailable",error=type(e).__name__,http_status=getattr(e,"code",None))
                if source=="Crossref" and getattr(e,"code",None)==404:
                    try: row.update(crossref_fallback(doi,titles.get(doi)))
                    except Exception as fallback: row["fallback_error"]=type(fallback).__name__
            rows.append(row);time.sleep(1.2)
    result={"checked_at":datetime.datetime.now(datetime.timezone.utc).isoformat(),"note":"Counts are provider-specific, not additive. Independence requires manual review; null means unknown. Concept/version DOIs may overlap.","results":rows,"citation_groups":citation_groups(rows)}
    Path("academic-report.json").write_text(json.dumps(result,ensure_ascii=False,indent=2))
    lines=["# Academic citation monitor",result["checked_at"],result["note"],"","| DOI | Source | Status | Citation count |","|---|---|---|---|"]
    for r in rows:
        lines.append("| {} | {} | {} | {} |".format(r["doi"],r["source"],r["status"],r["citation_count"] if r["citation_count"] is not None else "Unknown"))
    lines.extend(["","## Citing publication groups (verified DOI / explicit IsVersionOf only)","","| Group DOI | Citing DOI versions | Sources |","|---|---|---|"])
    for g in result["citation_groups"]:
        lines.append("| {} | {} | {} |".format(g["family"],", ".join(g["dois"]),", ".join(g["sources"])))
    Path("academic-report.md").write_text("\n".join(lines)+"\n")
if __name__=="__main__":run()
