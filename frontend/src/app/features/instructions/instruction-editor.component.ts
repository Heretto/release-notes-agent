import { Component, OnInit, ChangeDetectionStrategy, inject } from '@angular/core';
import { Subscription, catchError, concatMap, debounceTime, distinctUntilChanged, first, from, map, of, switchMap } from 'rxjs';
import { FormBuilder, FormGroup, Validators, ReactiveFormsModule, FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { MatProgressSpinnerModule } from '@angular/material/progress-spinner';
import { MatDialog } from '@angular/material/dialog';
import { MatSnackBar } from '@angular/material/snack-bar';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatInputModule } from '@angular/material/input';
import { MatButtonModule } from '@angular/material/button';
import { MatSlideToggleModule } from '@angular/material/slide-toggle';
import { MatCheckboxModule } from '@angular/material/checkbox';
import { MatExpansionModule } from '@angular/material/expansion';
import { MatIconModule } from '@angular/material/icon';
import { MatTooltipModule } from '@angular/material/tooltip';
import { MatSelectModule } from '@angular/material/select';
import { MatButtonToggleModule } from '@angular/material/button-toggle';
import { HopAgentService, AgentSummary, HopHerettoService, openHerettoFolderBrowser } from '@heretto/hop-ui';
import { InstructionSet, TopicLayout, InstructionsService, JiraRelease } from '../../core/services/instructions.service';
import { CredentialsService, JiraCredentialOption } from '../../core/services/credentials.service';
import { CHUNKING_STRATEGIES } from '../../core/services/jobs.service';
import { JqlPart, JqlVariableSpec, defaultsOf, jqlParts, variableNames } from '../../core/jql-variables';

/** The releases card opens on the most recent few; everything older is a press away. */
const FIRST_RELEASES = 5;
const MORE_RELEASES = 10;

@Component({
  selector: 'app-instruction-editor',
  standalone: true,
  imports: [
    RouterLink,
    ReactiveFormsModule,
    FormsModule,
    MatProgressSpinnerModule,
    MatFormFieldModule,
    MatInputModule,
    MatButtonModule,
    MatSlideToggleModule,
    MatCheckboxModule,
    MatExpansionModule,
    MatIconModule,
    MatTooltipModule,
    MatSelectModule,
    MatButtonToggleModule
  ],
  template: `
    <div class="editor-container hop-page">
      <div class="editor-header">
        <div class="heading">
          <button mat-icon-button type="button" matTooltip="Back to instructions" (click)="onCancel()">
            <mat-icon>arrow_back</mat-icon>
          </button>
          <div>
            <h1>{{ data?.id ? (data?.name || 'Edit Instruction Set') : 'New Instruction Set' }}</h1>
            <p class="subtitle">
              Which Jira issues a release reads, which agents turn them into notes, and the
              shape of the DITA that comes out.
            </p>
          </div>
        </div>
      </div>

      @if (loading) {
        <div class="loading"><mat-spinner></mat-spinner></div>
      } @else {
      <div class="editor-body">
      <form [formGroup]="form">
        <div class="form-section">
          <h3>Basic information</h3>

          <mat-form-field appearance="outline" class="full-width">
            <mat-label>Name</mat-label>
            <input matInput formControlName="name" required>
            @if (form.get('name')?.hasError('required')) {
              <mat-error>Name is required</mat-error>
            }
          </mat-form-field>

          <mat-form-field appearance="outline" class="full-width">
            <mat-label>Description</mat-label>
            <textarea matInput formControlName="description" rows="2"></textarea>
            <mat-hint>Brief description of what this instruction set does</mat-hint>
          </mat-form-field>

          <mat-form-field appearance="outline" class="full-width">
            <mat-label>Product name</mat-label>
            <input matInput formControlName="product_name" placeholder="e.g. Heretto CCMS">
            <mat-hint>Used in topic titles and when the agents talk about the product</mat-hint>
          </mat-form-field>

          <div class="default-toggle">
            <mat-slide-toggle formControlName="is_default">
              Set as default instruction set
            </mat-slide-toggle>
            <mat-icon
              matTooltip="Default instruction sets are pre-selected when creating new jobs"
              class="info-icon">
              info
            </mat-icon>
          </div>
        </div>

        <div class="form-section">
          <h3>Jira</h3>

          @if (jiraCredentials.length === 0) {
            <div class="hint-box">
              <mat-icon>info</mat-icon>
              <span>No Jira credentials yet. Add one in the Credentials page first.</span>
            </div>
          }

          @if (jiraCredentials.length > 0) {
            <mat-form-field appearance="outline" class="full-width">
              <mat-label>Jira credential</mat-label>
              <mat-select formControlName="jira_credential_id">
                <mat-option [value]="null">Use any available (org default)</mat-option>
                @for (cred of jiraCredentials; track cred.id) {
                  <mat-option [value]="cred.id">
                    {{ cred.name }} ({{ cred.server_url }})
                  </mat-option>
                }
              </mat-select>
              <mat-hint>Which Jira connection this instruction set's query runs against</mat-hint>
            </mat-form-field>
          }

          <div class="source-switch">
            <span class="source-label">Source</span>
            <mat-button-toggle-group formControlName="source_mode" aria-label="Issue source">
              <mat-button-toggle value="jql">JQL query</mat-button-toggle>
              <mat-button-toggle value="releases">Jira releases</mat-button-toggle>
            </mat-button-toggle-group>
            <p class="muted source-help">
              @if (isReleasesMode) {
                The agent reads the releases (fix versions) Jira tracks for a project. You pick one when you start a release.
              } @else {
                Write the query yourself, with variables for anything that changes per release.
              }
            </p>
          </div>

          @if (isReleasesMode) {
            <!-- subscriptSizing="dynamic": the hint wraps in a half-width field, and the
                 default fixed one-line subscript lets it run into the card below. -->
            <div class="two-up">
              <mat-form-field appearance="outline" subscriptSizing="dynamic">
                <mat-label>Project key</mat-label>
                <input matInput class="mono upper" formControlName="jira_project" placeholder="HER" required>
                @if (form.get('jira_project')?.hasError('required')) {
                  <mat-error>A Jira project key is required</mat-error>
                }
              </mat-form-field>

              <mat-form-field appearance="outline" subscriptSizing="dynamic">
                <mat-label>Additional filter</mat-label>
                <input matInput class="mono" formControlName="extra_jql" placeholder="status in (Done, Released)">
                <mat-hint>Optional JQL added to every release query</mat-hint>
              </mat-form-field>
            </div>

            <div class="vars-card">
              <div class="vars-head">
                <span class="vars-title">Releases detected</span>
                <span class="muted">{{ releasesStatus }}</span>
              </div>
              @if (releases.length) {
                <div class="release-list">
                  @for (release of releases; track release.name) {
                    <div class="release-row">
                      <span class="release-name">{{ release.name }}</span>
                      <span class="release-chip" [class.released]="release.released">
                        {{ release.released ? 'Released' : 'Unreleased' }}
                      </span>
                      <span class="release-date">{{ releaseDateText(release) }}</span>
                      <span class="release-count">{{ release.issue_count }} issues</span>
                    </div>
                  }
                </div>
              }
              @if (releasesHasMore) {
                <button type="button" class="load-more" (click)="loadMoreReleases()" [disabled]="loadingReleases">
                  {{ loadingReleases ? 'Loading…' : 'Load ' + nextBatchSize + ' more' }}
                </button>
              }
              <div class="vars-preview">
                <span class="vars-col">Query for each release</span>
                <div class="query-preview">{{ releaseQueryPreview }}</div>
              </div>
            </div>
          } @else {
          <!-- subscriptSizing="dynamic": the hint wraps to two lines, and the default fixed
               one-line subscript lets it run into the Variables card below. -->
          <mat-form-field appearance="outline" class="full-width jql-field" subscriptSizing="dynamic">
            <mat-label>JQL query</mat-label>
            <textarea matInput formControlName="jql_query" rows="3" required
                      placeholder="e.g., project = MYPROJECT AND fixVersion = '1.0' ORDER BY created DESC"></textarea>
            @if (form.get('jql_query')?.hasError('required')) {
              <mat-error>JQL query is required</mat-error>
            }
            <mat-hint>Selects the issues a job evaluates for release notes. Wrap anything that changes per release in braces — <code>&#123;version&#125;</code> — to make it a variable.</mat-hint>
          </mat-form-field>

          <div class="vars-card">
            <div class="vars-head">
              <span class="vars-title">Variables</span>
              <span class="muted">
                {{ variableNames.length ? variableNames.length + ' found in the query' : 'None found in the query' }}
              </span>
            </div>

            @if (variableNames.length) {
              <div class="vars-grid">
                <span class="vars-col">Variable</span>
                <span class="vars-col">Label</span>
                <span class="vars-col">Default value</span>
                <span class="vars-col">Hint</span>
                @for (name of variableNames; track name) {
                  <code class="var-token">{{ token(name) }}</code>
                  <input class="var-input" [ngModel]="variableSpecs[name].label" [ngModelOptions]="{standalone: true}"
                         (ngModelChange)="setVariable(name, 'label', $event)" [placeholder]="name">
                  <input class="var-input mono" [ngModel]="variableSpecs[name].default" [ngModelOptions]="{standalone: true}"
                         (ngModelChange)="setVariable(name, 'default', $event)" placeholder="Optional">
                  <input class="var-input" [ngModel]="variableSpecs[name].hint" [ngModelOptions]="{standalone: true}"
                         (ngModelChange)="setVariable(name, 'hint', $event)" placeholder="Where to find this value">
                }
              </div>

              <div class="vars-preview">
                <span class="vars-col">Query with defaults</span>
                <div class="query-preview">
                  @for (part of previewParts; track $index) {
                    @if (part.isVar) {
                      <span class="chip-filled">{{ part.text }}</span>
                    } @else if (part.isEmpty) {
                      <span class="chip-missing" matTooltip="No default — whoever starts a release fills this in">{{ part.text }}</span>
                    } @else {
                      <span>{{ part.text }}</span>
                    }
                  }
                </div>
              </div>
            } @else {
              <p class="muted vars-empty">
                No variables yet. Example: <code>fixVersion = &#123;version&#125; ORDER BY created ASC</code>
              </p>
            }
          </div>

          }

          @if (!isReleasesMode) {
          <mat-expansion-panel class="jql-help">
            <mat-expansion-panel-header>
              <mat-panel-title>
                <mat-icon>help</mat-icon>
                JQL query examples
              </mat-panel-title>
            </mat-expansion-panel-header>
            <div class="jql-examples">
              <ul>
                <li><code>project = PROJ AND fixVersion = "1.0"</code> — all tickets for version 1.0</li>
                <li><code>project = PROJ AND status = Done AND resolved >= -30d</code> — recently completed tickets</li>
                <li><code>project = PROJ AND labels = "release-notes"</code> — tickets tagged for release notes</li>
                <li><code>project = PROJ AND component = "Backend" ORDER BY priority DESC</code> — one component, by priority</li>
              </ul>
            </div>
          </mat-expansion-panel>
          }
        </div>

        <div class="form-section">
          <h3>Agents</h3>
          <p class="section-hint">
            The writer drafts every release note as DITA and is the agent you work with in the
            workspace. The analysis agent decides which issues matter and how the notes are
            organized; leave it unset to use the writer for both.
          </p>

          @if (agents.length === 0) {
            <div class="hint-box">
              <mat-icon>info</mat-icon>
              <span>No agents yet. <a routerLink="/agents">Create one</a> to get started.</span>
            </div>
          }

          <mat-form-field appearance="outline" class="full-width">
            <mat-label>Writer agent</mat-label>
            <mat-select formControlName="writer_agent_id" required>
              @for (agent of agents; track agent.id) {
                <mat-option [value]="agent.id">
                  {{ agent.name }}@if (!agent.ai_configuration) { <span class="muted"> (no AI configuration)</span> }
                </mat-option>
              }
            </mat-select>
            @if (form.get('writer_agent_id')?.hasError('required')) {
              <mat-error>A writer agent is required</mat-error>
            }
          </mat-form-field>

          <mat-form-field appearance="outline" class="full-width">
            <mat-label>Analysis agent</mat-label>
            <mat-select formControlName="analysis_agent_id">
              <mat-option [value]="null">Same as the writer</mat-option>
              @for (agent of agents; track agent.id) {
                <mat-option [value]="agent.id">{{ agent.name }}</mat-option>
              }
            </mat-select>
            <mat-hint>Evaluates issues and organizes the notes</mat-hint>
          </mat-form-field>
        </div>

        <div class="form-section">
          <h3>Relevance</h3>

          <mat-form-field appearance="outline" class="full-width">
            <mat-label>What counts as a change users need to know about</mat-label>
            <textarea matInput formControlName="relevance_guidance" rows="3"
                      placeholder="e.g. Anything that changes the UI, an API response, a default, or a limit. Internal refactors and test work are not relevant."></textarea>
            <mat-hint>Shown to the analysis agent when it decides which issues become release notes</mat-hint>
          </mat-form-field>

        </div>

        <div class="form-section">
          <h3>Output</h3>

          <!-- subscriptSizing="dynamic": the hint runs to several lines, and the default fixed
               one-line subscript lets it run into the field below. -->
          <mat-form-field appearance="outline" class="full-width output-guidance" subscriptSizing="dynamic">
            <mat-label>Output guidance</mat-label>
            <!-- A code box: monospace, no soft wrapping, Tab indents. DITA examples pasted in
                 keep their indentation, and what is sent is exactly what was typed. -->
            <textarea matInput class="code-input" formControlName="output_guidance" rows="16"
                      wrap="off" spellcheck="false" autocomplete="off"
                      (keydown)="onGuidanceKeydown($event)"
                      placeholder="e.g. One group per product, in this order: Heretto CCMS, Heretto Portal, Cloud Publishing.
Each group starts with a bold paragraph naming the product and version, then a bulleted list:

  <p><b>Heretto CCMS 2026.10.22</b></p>
  <ul>
    <li>Fixed. We fixed ...</li>
  </ul>"></textarea>
            <mat-hint>
              Describe the topic: how notes are grouped and ordered, what each group's heading says,
              how each note is formatted. DITA examples are welcome and keep their formatting. The
              agent that organizes the notes and the writer read this, and at the start of each
              release an agent turns it into the topic's structure, which that release keeps.
              Left empty, each group is a section with a title. Tone and voice come from the writer
              agent's own instructions, not from here.
            </mat-hint>
          </mat-form-field>

          <mat-form-field appearance="outline" class="full-width">
            <mat-label>Topics</mat-label>
            <mat-select formControlName="chunking_strategy">
              @for (strategy of chunkingStrategies; track strategy.value) {
                <mat-option [value]="strategy.value">{{ strategy.label }} — {{ strategy.hint }}</mat-option>
              }
            </mat-select>
            <mat-hint>How release notes are split into DITA topics by default; it can be changed per job</mat-hint>
          </mat-form-field>

          <div class="heretto-toggle">
            <mat-checkbox formControlName="publish_to_heretto">
              Publish topics to Heretto when a run finishes
            </mat-checkbox>
          </div>

          @if (form.get('publish_to_heretto')?.value) {
            <div class="folder-field">
              <span class="folder-label">Folder in Heretto</span>
              @if (form.get('heretto_folder_id')?.value) {
                <div class="folder-chosen">
                  <mat-icon>folder</mat-icon>
                  <span class="folder-text">
                    @if (herettoFolderPath) {
                      <span class="folder-name">{{ herettoFolderName }}</span>
                      <span class="folder-where" [title]="herettoFolderPath">{{ herettoFolderPath }}</span>
                    } @else if (resolvingFolder) {
                      <span class="folder-name muted">Looking up the folder…</span>
                    } @else {
                      <span class="folder-name">{{ form.get('heretto_folder_id')?.value }}</span>
                      <span class="folder-where muted">
                        Heretto did not recognise this folder — it may have been moved or deleted.
                      </span>
                    }
                  </span>
                  <button mat-stroked-button type="button" (click)="chooseHerettoFolder()">Change</button>
                  <button mat-icon-button type="button" aria-label="Clear the folder"
                          (click)="clearHerettoFolder()"><mat-icon>close</mat-icon></button>
                </div>
              } @else {
                <button mat-stroked-button type="button" (click)="chooseHerettoFolder()">
                  <mat-icon>folder_open</mat-icon> Browse Heretto…
                </button>
              }
              <p class="muted folder-hint">Where the release-note topics are created</p>
            </div>
          }
        </div>
      </form>
      </div>
      }

      <div class="editor-actions">
        <button mat-button type="button" (click)="onCancel()" [disabled]="saving">Cancel</button>
        <button mat-raised-button color="primary" type="button"
                [disabled]="!form.valid || saving" (click)="onSave()">
          @if (saving) { <mat-spinner diameter="20"></mat-spinner> }
          @else { <span>{{ data?.id ? 'Save Changes' : 'Create' }}</span> }
        </button>
      </div>
    </div>
  `,
  changeDetection: ChangeDetectionStrategy.Eager,
  styles: [`
    .source-switch { margin-bottom: 16px; }
    .source-label { display: block; font-size: 12px; font-weight: 500; color: var(--text-secondary); margin-bottom: 6px; }
    .source-help { margin: 6px 0 0; font-size: 12px; }
    .two-up { display: grid; grid-template-columns: 160px 1fr; gap: 12px; align-items: start; margin-bottom: 18px; }
    .two-up mat-form-field { width: 100%; }
    .upper { text-transform: uppercase; }
    .release-list { display: flex; flex-direction: column; gap: 6px; }
    .release-row { display: flex; align-items: center; gap: 10px; padding: 9px 12px; border: 1px solid var(--border-default);
      border-radius: 6px; background: var(--bg-primary); }
    .release-name { font-family: var(--font-mono); font-size: 13px; font-weight: 600; min-width: 72px; }
    .release-chip { display: inline-flex; align-items: center; font-size: 11px; font-weight: 600; padding: 4px 8px;
      border-radius: 999px; background: var(--color-info-bg, var(--bg-secondary)); color: var(--color-info-text, var(--text-secondary)); }
    .release-chip.released { background: var(--color-success-bg); color: var(--color-success-text); }
    .release-date { flex: 1; font-size: 12px; color: var(--text-tertiary); }
    .release-count { font-size: 12px; color: var(--text-secondary); font-variant-numeric: tabular-nums; }
    .load-more { align-self: flex-start; background: none; border: none; padding: 6px 2px 0; cursor: pointer;
      font: inherit; font-size: 13px; font-weight: 500; color: var(--color-primary); }
    .load-more:disabled { color: var(--text-tertiary); cursor: default; }
    .jql-field, .output-guidance { margin-bottom: 12px; }
    .code-input { font-family: var(--font-mono); font-size: 13px; line-height: 1.5; tab-size: 2;
      white-space: pre; overflow-x: auto; overflow-wrap: normal; resize: vertical; }
    .folder-field { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; margin-bottom: 8px; }
    .folder-label { font-size: 12px; font-weight: 500; color: var(--text-secondary); }
    .folder-chosen { display: flex; align-items: center; gap: 8px; width: 100%;
      border: 1px solid var(--border-default); border-radius: 6px; padding: 8px 10px; }
    .folder-text { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
    .folder-name { font-size: 14px; font-weight: 500; overflow: hidden;
      text-overflow: ellipsis; white-space: nowrap; }
    .folder-where { font-family: var(--font-mono); font-size: 11px; color: var(--text-tertiary);
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap; direction: rtl; text-align: left; }
    .folder-hint { margin: 0; font-size: 12px; }
    .vars-card { border: 1px solid var(--border-default); border-radius: 8px; padding: 12px 14px; margin-bottom: 16px; background: var(--bg-secondary); }
    .vars-head { display: flex; align-items: baseline; gap: 10px; margin-bottom: 10px; }
    .vars-title { font-size: 13px; font-weight: 600; }
    .vars-grid { display: grid; grid-template-columns: 130px 1fr 1fr 1.3fr; gap: 6px 8px; align-items: center; }
    .vars-col { font-size: 11px; font-weight: 600; color: var(--text-tertiary); text-transform: uppercase; letter-spacing: 0.03em; }
    .var-token { font-family: var(--font-mono); font-size: 12px; font-weight: 600; padding: 6px 8px; border-radius: 4px;
      background: var(--color-accent-bg, var(--bg-primary)); color: var(--color-accent-text, var(--text-primary));
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .var-input { font: inherit; font-size: 13px; padding: 6px 8px; border: 1px solid var(--border-default);
      border-radius: 4px; background: var(--bg-primary); color: var(--text-primary); min-width: 0; }
    .var-input.mono { font-family: var(--font-mono); }
    .var-input:focus { outline: none; border-color: var(--color-primary); }
    .vars-preview { margin-top: 12px; display: flex; flex-direction: column; gap: 4px; }
    .query-preview { background: var(--bg-primary); border: 1px solid var(--border-default); border-radius: 6px;
      padding: 8px 10px; font-family: var(--font-mono); font-size: 12px; line-height: 1.6; word-break: break-word; }
    .chip-filled { background: var(--color-primary-bg); color: var(--color-primary-text); font-weight: 600; padding: 0 5px; border-radius: 4px; }
    .chip-missing { background: var(--color-error-bg); color: var(--color-error-text); font-weight: 600; padding: 0 5px; border-radius: 4px; }
    .vars-empty { font-size: 13px; margin: 0; }
    .vars-empty code, mat-hint code { font-family: var(--font-mono); font-size: 12px; }
    /* .editor-header, .heading and .subtitle come from hop-ui, so this page's header is
       the same object as the agent editor's. Only the width and the footer are ours. */
    .editor-container { max-width: 920px; }
    .loading { display: flex; justify-content: center; padding: 60px; }
    .editor-body { padding-bottom: 8px; }
    .editor-actions { display: flex; justify-content: flex-end; gap: 8px;
      border-top: 1px solid var(--border-default); padding-top: 16px; margin-top: 8px; }
    .form-section { margin-bottom: 28px; }
    .form-section h3 { color: var(--text-primary); margin-bottom: 8px; font-size: 16px; font-weight: 500; }
    .full-width { width: 100%; }
    .default-toggle { display: flex; align-items: center; gap: 10px; margin: 15px 0; }
    .heretto-toggle { margin: 12px 0; }
    .info-icon { font-size: 18px; color: var(--text-tertiary); cursor: help; }
    .jql-help { margin: 15px 0; background: var(--bg-secondary); box-shadow: none !important; }
    .jql-examples { padding: 15px; font-size: 14px; }
    .jql-examples ul { margin: 0; padding-left: 20px; }
    .jql-examples li { margin: 8px 0; }
    .jql-examples code { background: var(--bg-secondary); padding: 2px 6px; border-radius: 3px; font-family: var(--font-mono); font-size: 13px; }
    .section-hint { color: var(--text-secondary); font-size: 13px; margin: 0 0 15px 0; }
    .hint-box { display: flex; align-items: center; gap: 8px; background: var(--bg-secondary); padding: 10px 14px; border-radius: 4px; font-size: 14px; margin-bottom: 15px; }
    .muted { color: var(--text-tertiary); }
    mat-expansion-panel-header { padding-left: 0 !important; }
    mat-panel-title { display: flex; align-items: center; gap: 8px; color: var(--text-secondary); font-size: 14px; }
    mat-panel-title mat-icon { font-size: 20px; }
  `]
})
export class InstructionEditorComponent implements OnInit {
  form: FormGroup;
  agents: AgentSummary[] = [];
  jiraCredentials: JiraCredentialOption[] = [];
  chunkingStrategies = CHUNKING_STRATEGIES;

  private route = inject(ActivatedRoute);
  private router = inject(Router);
  private snackBar = inject(MatSnackBar);
  private dialog = inject(MatDialog);
  private heretto = inject(HopHerettoService);

  /** The layout as loaded, so fields the editor no longer shows survive a save. */
  private storedLayout: TopicLayout | null = null;

  /** The set being edited, or null while creating. Set once it has loaded. */
  data: InstructionSet | null = null;
  loading = false;
  saving = false;

  constructor(
    private fb: FormBuilder,
    private agentService: HopAgentService,
    private credentialsService: CredentialsService,
    private instructionsService: InstructionsService,
  ) {
    // Built empty and patched once the set arrives: on a page the data is fetched, not
    // handed in, so the form has to exist before it does.
    this.form = this.buildForm(null);
  }

  private buildForm(data: InstructionSet | null): FormGroup {
    this.variableSpecs = { ...(data?.variables || {}) };
    // Kept whole so a save carries the removed modes' settings through untouched.
    this.storedLayout = data?.layout || null;
    return this.fb.group({

      name: [data?.name || '', Validators.required],
      description: [data?.description || ''],
      product_name: [data?.product_name || ''],
      source_mode: [data?.source_mode || 'jql'],
      jira_project: [data?.jira_project || ''],
      extra_jql: [data?.extra_jql || ''],
      jql_query: [data?.jql_query || ''],
      jira_credential_id: [data?.jira_credential_id || null],
      writer_agent_id: [data?.writer_agent_id || null, Validators.required],
      analysis_agent_id: [data?.analysis_agent_id || null],
      relevance_guidance: [data?.relevance_guidance || ''],
      chunking_strategy: [data?.chunking_strategy || 'single'],
      output_guidance: [data?.layout?.guidance || ''],
      heretto_folder_id: [data?.heretto_folder_id || ''],
      heretto_credential_id: [data?.heretto_credential_id || null],
      // Shown instead of the id. Not stored — the id is what publishing needs, and a
      // remembered path would go stale the moment someone moves the folder in Heretto.
      heretto_folder_path: [''],
      publish_to_heretto: [data?.publish_to_heretto || false],
      is_default: [data?.is_default || false]
    });
  }

  /** Jira's releases for the project key typed above, in "releases" mode. */
  releases: JiraRelease[] = [];
  releasesStatus = '';
  releasesHasMore = false;
  loadingReleases = false;
  private releasesTotal = 0;
  private releasesNextStart = 0;
  private releasesRequest?: Subscription;

  /** The card opens on the most recent few; everything older is a press away. */
  get nextBatchSize(): number {
    return Math.min(MORE_RELEASES, Math.max(this.releasesTotal - this.releases.length, 1));
  }

  get isReleasesMode(): boolean {
    return this.form?.get('source_mode')?.value === 'releases';
  }

  /** The query every release in this mode runs, with the release name standing in. */
  get releaseQueryPreview(): string {
    const project = (this.form?.get('jira_project')?.value || '').trim().toUpperCase();
    const extra = (this.form?.get('extra_jql')?.value || '').trim();
    if (!project) return 'Enter a project key to see the query each release will run.';
    return `project = ${project} AND fixVersion = "…"${extra ? ` AND (${extra})` : ''} ORDER BY created ASC`;
  }

  releaseDateText(release: JiraRelease): string {
    if (!release.date) return '';
    return `${release.released ? 'Released ' : 'Due '}${release.date}`;
  }

  /**
   * Jira is the only place a release list exists, so it is read live. Only a saved
   * instruction set can be asked — the endpoint resolves the Jira credential from the
   * stored row — so a new one shows the project key's query and nothing else until saved.
   */
  private loadReleases(): void {
    if (!this.isReleasesMode) return;
    const project = (this.form.get('jira_project')?.value || '').trim();
    this.releases = [];
    this.releasesTotal = 0;
    this.releasesNextStart = 0;
    this.releasesHasMore = false;
    if (!project) {
      this.releasesStatus = '';
      return;
    }
    if (!this.data?.id) {
      this.releasesStatus = 'Save the instruction set to see its releases';
      return;
    }
    this.fetchReleases(FIRST_RELEASES);
  }

  loadMoreReleases(): void {
    if (!this.loadingReleases) this.fetchReleases(MORE_RELEASES);
  }

  private fetchReleases(count: number): void {
    if (!this.data?.id) return;
    this.loadingReleases = true;
    if (!this.releases.length) this.releasesStatus = 'Loading…';
    this.releasesRequest?.unsubscribe();
    this.releasesRequest = this.instructionsService
      .listReleases(this.data.id, this.releasesNextStart, count)
      .subscribe({
        next: result => {
          this.loadingReleases = false;
          this.releases = [...this.releases, ...result.releases];
          this.releasesTotal = result.total;
          this.releasesNextStart = result.next_start;
          this.releasesHasMore = result.has_more;
          this.releasesStatus = this.releases.length
            ? `${this.releases.length} of ${result.total} in ${result.project}`
            : `No releases found in ${result.project}.`;
        },
        error: error => {
          this.loadingReleases = false;
          this.releasesHasMore = false;
          this.releasesStatus = error.error?.detail || 'Could not read releases from Jira';
        }
          });
  }

  /** Put a loaded set into the form, replacing whatever was there. */
  private apply(data: InstructionSet | null): void {
    this.data = data;
    this.form = this.buildForm(data);
    this.wireFormRules();
    if (data?.heretto_folder_id) {
      this.resolveHerettoFolder(data.heretto_folder_id, data.heretto_credential_id || null);
    }
  }

  /** Spec metadata per variable, kept for tokens that come and go while editing. */
  variableSpecs: Record<string, JqlVariableSpec> = {};

  /** The tokens currently in the query — the editor rows follow this, not the stored keys. */
  get variableNames(): string[] {
    const names = variableNames(this.form?.get('jql_query')?.value || '');
    // A token typed just now has no spec yet; give it a blank one so the row can bind.
    for (const name of names) {
      if (!this.variableSpecs[name]) this.variableSpecs[name] = { label: '', default: '', hint: '' };
    }
    return names;
  }

  /** The query as it would run using each variable's default. */
  get previewParts(): JqlPart[] {
    return jqlParts(this.form?.get('jql_query')?.value || '', defaultsOf(this.variableSpecs));
  }

  /** The literal token text. Built here because `&#123;{{ name }}` confuses the template parser. */
  token(name: string): string {
    return `{${name}}`;
  }

  setVariable(name: string, field: keyof JqlVariableSpec, value: string): void {
    this.variableSpecs[name] = { ...this.variableSpecs[name], [field]: value };
  }

  ngOnInit(): void {
    this.agentService.listAgents().subscribe(agents => {
      this.agents = agents.filter(a => a.is_active || a.id === this.data?.writer_agent_id || a.id === this.data?.analysis_agent_id);
      // A single agent is the obvious choice for a new instruction set.
      if (!this.form.value.writer_agent_id && this.agents.length === 1) {
        this.form.patchValue({ writer_agent_id: this.agents[0].id });
      }
    });
    this.credentialsService.getJiraCredentials().subscribe(credentials => {
      this.jiraCredentials = credentials;
    });


    const id = this.route.snapshot.paramMap.get('id');
    if (id) {
      this.loading = true;
      this.instructionsService.getInstructionSet(id).subscribe({
        next: set => {
          this.apply(set);
          this.loading = false;
        },
        error: () => {
          this.loading = false;
          this.snackBar.open('Could not open that instruction set', 'Close', { duration: 5000 });
          this.router.navigate(['/instructions']);
        }
      });
      return;
    }

    // Duplicating: the set to copy is handed over in navigation state rather than fetched,
    // because it is already loaded and has had its id and timestamps stripped.
    const duplicate = (history.state || {}).duplicateOf as InstructionSet | undefined;
    if (duplicate) {
      this.form = this.buildForm(duplicate);
      this.wireFormRules();
      this.data = null;  // a copy is a new set, however it was seeded
    } else {
      this.apply(null);
    }
  }

  /** Rules that keep controls in step. Re-applied whenever the form is rebuilt. */
  private wireFormRules(): void {
    // Only the active mode's field is required, so the validators move with the switch.
    this.applyModeValidators();
    this.form.get('source_mode')?.valueChanges.subscribe(() => {
      this.applyModeValidators();
      this.loadReleases();
    });
    this.form.get('jira_project')?.valueChanges
      .pipe(debounceTime(400), distinctUntilChanged())
      .subscribe(() => this.loadReleases());
    this.loadReleases();
  }

  /**
   * Tab indents instead of leaving the field, so DITA can be typed as well as pasted.
   * Escape-then-Tab still moves focus on, for keyboard users.
   */
  private escapedTab = false;

  onGuidanceKeydown(event: KeyboardEvent): void {
    if (event.key === 'Escape') { this.escapedTab = true; return; }
    if (event.key !== 'Tab' || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey || this.escapedTab) {
      this.escapedTab = false;
      return;
    }
    event.preventDefault();
    const box = event.target as HTMLTextAreaElement;
    // execCommand keeps the browser's undo history; setRangeText is the fallback.
    if (!document.execCommand?.('insertText', false, '  ')) {
      box.setRangeText('  ', box.selectionStart, box.selectionEnd, 'end');
      box.dispatchEvent(new Event('input'));
    }
  }

  private applyModeValidators(): void {
    const jql = this.form.get('jql_query');
    const project = this.form.get('jira_project');
    if (this.isReleasesMode) {
      jql?.clearValidators();
      project?.setValidators(Validators.required);
    } else {
      jql?.setValidators(Validators.required);
      project?.clearValidators();
    }
    jql?.updateValueAndValidity({ emitEvent: false });
    project?.updateValueAndValidity({ emitEvent: false });
  }

  resolvingFolder = false;

  /** The folder's full path in Heretto, once known. */
  get herettoFolderPath(): string {
    return this.form?.get('heretto_folder_path')?.value || '';
  }

  /** Just the folder itself — the last segment of the path. */
  get herettoFolderName(): string {
    const path = this.herettoFolderPath;
    return path.split('/').filter(Boolean).pop() || path;
  }

  /**
   * Turn a stored folder id into a name to show.
   *
   * Looked up rather than stored: a path kept in our database is wrong the moment someone
   * moves or renames the folder in Heretto, and it would be wrong silently. The id does not
   * say which connection it belongs to — publishing resolves the organization's Heretto
   * credential the same way — so each connection is tried until one recognises it.
   */
  private resolveHerettoFolder(folderId: string, credentialId: string | null): void {
    if (!folderId) return;
    this.resolvingFolder = true;

    // One request, to the connection the folder was chosen from. Instruction sets saved
    // before that was recorded have none, so those try each connection in turn — right
    // for a single connection and a guess beyond it, which is why it is stored now.
    const named = credentialId
      ? this.heretto.openFolder(credentialId, folderId, true).pipe(
          map(listing => listing.path || listing.name),
          catchError(() => of('')),
        )
      : this.heretto.connections().pipe(
          switchMap(connections => from(connections).pipe(
            concatMap(connection => this.heretto.openFolder(connection.id, folderId, true).pipe(
              map(listing => listing.path || listing.name),
              catchError(() => of('')),   // not this connection's folder; try the next
            )),
            first(label => !!label, ''),
          )),
        );

    named.subscribe({
      next: label => {
        this.resolvingFolder = false;
        if (label) this.form.patchValue({ heretto_folder_path: label });
      },
      error: () => this.resolvingFolder = false,
    });
  }

  chooseHerettoFolder(): void {
    openHerettoFolderBrowser(this.dialog, {
      title: 'Where should release notes be published?',
      purpose: 'The topics this instruction set produces are created in this folder.',
      folderId: this.form.get('heretto_folder_id')?.value || null,
      credentialId: this.form.get('heretto_credential_id')?.value || null,
    }).subscribe(folder => {
      if (!folder) return;
      this.form.patchValue({
        heretto_folder_id: folder.id,
        // The connection travels with the folder: an id chosen here means nothing in
        // another Heretto, and publishing has to know which one to talk to.
        heretto_credential_id: folder.credential_id,
        heretto_folder_path: folder.path || folder.name,
      });
      this.form.markAsDirty();
    });
  }

  clearHerettoFolder(): void {
    this.form.patchValue({ heretto_folder_id: '', heretto_credential_id: null, heretto_folder_path: '' });
    this.form.markAsDirty();
  }

  onCancel(): void {
    this.router.navigate(['/instructions']);
  }

  onSave(): void {
    if (!this.form.valid) return;
    const value = { ...this.form.value };
    for (const key of ['description', 'product_name', 'relevance_guidance', 'heretto_folder_id']) {
      if (typeof value[key] === 'string' && !value[key].trim()) value[key] = null;
    }
    value.layout = {
      ...(this.storedLayout || {}),
      mode: 'agent',
      // Only blank lines and trailing space are trimmed: a DITA example's first line keeps
      // its indentation.
      guidance: (value.output_guidance || '').replace(/^(?:[ \t]*\n)+/, '').trimEnd(),
    };
    for (const key of ['output_guidance', 'heretto_folder_path']) {
      delete value[key];
    }

    if (this.isReleasesMode) {
      // The query is built per release from these two; a template would have nothing to fill.
      value.jira_project = (value.jira_project || '').trim().toUpperCase();
      value.extra_jql = (value.extra_jql || '').trim() || null;
      value.jql_query = '';
      value.variables = {};
    } else {
      value.jira_project = null;
      value.extra_jql = null;
      // Send specs only for tokens the query still contains. The server normalizes too, but
      // sending the stale ones would make the request disagree with what the editor showed.
      const names = this.variableNames;
      value.variables = Object.fromEntries(names.map(name => [name, this.variableSpecs[name]]));
    }
    this.save(value);
  }

  /**
   * The page owns persistence now. The list used to do it after the dialog closed, which
   * cannot work when the form is a route someone may arrive at directly.
   */
  private save(value: any): void {
    this.saving = true;
    const request = this.data?.id
      ? this.instructionsService.updateInstructionSet(this.data.id, value)
      : this.instructionsService.createInstructionSet(value);

    request.subscribe({
      next: () => {
        this.saving = false;
        this.snackBar.open(
          this.data?.id ? 'Instruction set saved' : 'Instruction set created',
          'Close', { duration: 3000 });
        this.router.navigate(['/instructions']);
      },
      error: error => {
        this.saving = false;
        this.snackBar.open(
          error.error?.detail || 'Could not save the instruction set', 'Close', { duration: 6000 });
      }
    });
  }
}
